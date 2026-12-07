//! End-to-end check that a retried usage record collapses to one canonical row.

mod common;

use std::panic::{resume_unwind, AssertUnwindSafe};
use std::time::{Duration, Instant};

use common::{clickhouse, clickhouse_database, clickhouse_url, kafka_hosts, table, topic, Service};
use futures::FutureExt;
use rdkafka::admin::{AdminClient, AdminOptions, NewTopic, TopicReplication};
use rdkafka::client::DefaultClientContext;
use rdkafka::consumer::{BaseConsumer, Consumer};
use rdkafka::{ClientConfig, Offset, TopicPartitionList};
use usage_ingestion_proto::usage_ingestion::v1::{BillingUsageRecord, IngestBillingUsageRequest};
use uuid::Uuid;

/// Fixed so both rows land in one monthly partition, the scope ReplacingMergeTree collapses within.
const FIRST_EVENT_TIMESTAMP_MS: i64 = 1_718_409_600_000; // 2024-06-15T00:00:00Z
const EXPECTED_TIMESTAMP: &str = "2024-06-15 00:00:00.000000";

fn record(record_id: &str, timestamp_ms: i64) -> BillingUsageRecord {
    BillingUsageRecord {
        record_id: record_id.to_string(),
        producer_id: "usage-ingestion-e2e".to_string(),
        team_id: 1,
        usage_key: "e2e_records".to_string(),
        unit: "record".to_string(),
        quantity: 1,
        timestamp_ms,
    }
}

async fn create_isolated_topic(hosts: &str, topic_name: &str) {
    let admin: AdminClient<DefaultClientContext> = ClientConfig::new()
        .set("bootstrap.servers", hosts)
        .create()
        .expect("failed to create Kafka admin client");
    let new_topic = NewTopic::new(topic_name, 1, TopicReplication::Fixed(1));
    let opts = AdminOptions::new().operation_timeout(Some(Duration::from_secs(10)));
    for result in admin
        .create_topics(&[new_topic], &opts)
        .await
        .expect("create_topics failed")
    {
        result.expect("failed to create isolated usage-ingestion topic");
    }

    let verifier: BaseConsumer = ClientConfig::new()
        .set("bootstrap.servers", hosts)
        .set("group.id", format!("usage-dedup-meta-{}", Uuid::new_v4()))
        .create()
        .expect("failed to create metadata verifier");
    let deadline = Instant::now() + Duration::from_secs(30);
    loop {
        let ready = verifier
            .fetch_metadata(Some(topic_name), Duration::from_secs(5))
            .ok()
            .is_some_and(|metadata| {
                metadata.topics().iter().any(|meta| {
                    meta.name() == topic_name
                        && meta.error().is_none()
                        && meta.partitions().len() == 1
                        && meta
                            .partitions()
                            .iter()
                            .all(|p| p.error().is_none() && p.leader() >= 0)
                })
            });
        if ready {
            return;
        }
        assert!(
            Instant::now() < deadline,
            "timed out waiting for isolated topic {topic_name} partition leader"
        );
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
}

async fn delete_isolated_topic(hosts: &str, topic_name: &str) {
    let admin: AdminClient<DefaultClientContext> = ClientConfig::new()
        .set("bootstrap.servers", hosts)
        .create()
        .expect("failed to create Kafka admin client");
    let opts = AdminOptions::new().operation_timeout(Some(Duration::from_secs(10)));
    let _ = admin.delete_topics(&[topic_name], &opts).await;
}

async fn clickhouse_best_effort(client: &reqwest::Client, url: &str, query: &str) {
    let _ = client.post(url).body(query.to_string()).send().await;
}

fn high_watermark(consumer: &BaseConsumer, topic_name: &str) -> i64 {
    let (_, high) = consumer
        .fetch_watermarks(topic_name, 0, Duration::from_secs(10))
        .expect("failed to fetch topic watermarks");
    high
}

fn group_committed_offset(consumer: &BaseConsumer, topic_name: &str) -> Option<i64> {
    let mut tpl = TopicPartitionList::new();
    tpl.add_partition(topic_name, 0);
    let committed = consumer
        .committed_offsets(tpl, Duration::from_secs(5))
        .ok()?;
    match committed.find_partition(topic_name, 0)?.offset() {
        Offset::Offset(offset) => Some(offset),
        _ => None,
    }
}

fn downstream_fence_satisfied(
    committed_offset: Option<i64>,
    second_offset: i64,
    observed_count: u64,
) -> bool {
    committed_offset.is_some_and(|committed| committed > second_offset) && observed_count >= 1
}

#[derive(Debug, PartialEq, Eq)]
struct WitnessRow {
    offset: i64,
    record_id: String,
    timestamp: String,
}

fn parse_witness_rows(tsv: &str) -> Result<Vec<WitnessRow>, String> {
    let mut rows = Vec::new();
    for line in tsv.lines() {
        if line.trim().is_empty() {
            continue;
        }
        let mut parts = line.split('\t');
        let offset_str = parts
            .next()
            .ok_or_else(|| format!("malformed witness row (missing offset): {line:?}"))?;
        let record_id = parts
            .next()
            .ok_or_else(|| format!("malformed witness row (missing record_id): {line:?}"))?;
        let timestamp = parts
            .next()
            .ok_or_else(|| format!("malformed witness row (missing timestamp): {line:?}"))?;
        if parts.next().is_some() {
            return Err(format!("malformed witness row (extra columns): {line:?}"));
        }
        let offset = offset_str
            .parse::<i64>()
            .map_err(|err| format!("malformed witness offset {offset_str:?}: {err}"))?;
        rows.push(WitnessRow {
            offset,
            record_id: record_id.to_string(),
            timestamp: timestamp.to_string(),
        });
    }
    Ok(rows)
}

fn verify_witness_offsets(
    rows: &[WitnessRow],
    first_offset: i64,
    second_offset: i64,
    expected_record_id: &str,
    expected_timestamp: &str,
) -> Result<(), String> {
    for expected_offset in [first_offset, second_offset] {
        let Some(row) = rows.iter().find(|r| r.offset == expected_offset) else {
            return Err(format!(
                "missing ingested witness row for offset {expected_offset} \
                 (expected offsets [{first_offset}, {second_offset}], observed={rows:?})"
            ));
        };
        if row.record_id != expected_record_id || row.timestamp != expected_timestamp {
            return Err(format!(
                "witness row at offset {expected_offset} did not match expected record \
                 (expected record_id={expected_record_id:?} timestamp={expected_timestamp:?}, \
                 got record_id={:?} timestamp={:?})",
                row.record_id, row.timestamp
            ));
        }
    }
    Ok(())
}

fn assert_single_canonical_row(canonical: &[&str]) -> Result<(), String> {
    if canonical.len() != 1 {
        return Err(format!("expected one canonical row: {canonical:?}"));
    }
    if canonical[0] != EXPECTED_TIMESTAMP {
        return Err(format!(
            "expected original timestamp {EXPECTED_TIMESTAMP}, got {:?}",
            canonical[0]
        ));
    }
    Ok(())
}

#[tokio::test]
#[ignore = "requires a local Kafka and ClickHouse with migration 0303; run with --ignored"]
async fn retried_record_with_original_timestamp_deduplicates() {
    let clickhouse_url = clickhouse_url();
    let db = clickhouse_database();
    let table = table();
    let hosts = kafka_hosts();
    let suffix = Uuid::new_v4().simple().to_string();
    let isolated_topic = format!("{}_dedup_{suffix}", topic());
    let isolated_group = format!("clickhouse_billing_usage_records_dedup_{suffix}");
    let kafka_table = format!("{db}.kafka_billing_usage_records_dedup_{suffix}");
    let mv_table = format!("{db}.billing_usage_records_dedup_mv_{suffix}");
    let witness_table = format!("{db}.billing_usage_records_dedup_witness_{suffix}");
    let witness_mv = format!("{db}.billing_usage_records_dedup_witness_mv_{suffix}");

    create_isolated_topic(&hosts, &isolated_topic).await;

    let http = reqwest::Client::new();
    let organization_id = Uuid::new_v4();
    let service =
        Service::start_with_topic(500, organization_id, None, isolated_topic.clone()).await;

    let outcome = AssertUnwindSafe(async {
        clickhouse(
            &http,
            &clickhouse_url,
            &format!(
                "CREATE TABLE {kafka_table} (
                    schema_version UInt8,
                    record_id String,
                    producer_id LowCardinality(String),
                    team_id Int64,
                    organization_id UUID,
                    usage_key LowCardinality(String),
                    unit LowCardinality(String),
                    quantity Int64,
                    timestamp DateTime64(6, 'UTC'),
                    inserted_at DateTime64(6, 'UTC')
                ) ENGINE = Kafka('{hosts}', '{isolated_topic}', '{isolated_group}', 'JSONEachRow')
                SETTINGS
                    date_time_input_format = 'best_effort',
                    kafka_num_consumers = 1,
                    kafka_thread_per_consumer = 1,
                    kafka_skip_broken_messages = 0"
            ),
        )
        .await;
        clickhouse(
            &http,
            &clickhouse_url,
            &format!(
                "CREATE TABLE {witness_table} (
                    record_id String,
                    timestamp DateTime64(6, 'UTC'),
                    _offset UInt64,
                    _partition UInt64
                ) ENGINE = MergeTree()
                ORDER BY (_partition, _offset)"
            ),
        )
        .await;
        clickhouse(
            &http,
            &clickhouse_url,
            &format!(
                "CREATE MATERIALIZED VIEW {mv_table}
                TO {table}
                AS SELECT
                    schema_version,
                    record_id,
                    producer_id,
                    team_id,
                    organization_id,
                    usage_key,
                    unit,
                    quantity,
                    timestamp,
                    inserted_at,
                    _timestamp,
                    _offset,
                    _partition
                FROM {kafka_table}"
            ),
        )
        .await;
        clickhouse(
            &http,
            &clickhouse_url,
            &format!(
                "CREATE MATERIALIZED VIEW {witness_mv}
                TO {witness_table}
                AS SELECT
                    record_id,
                    timestamp,
                    _offset,
                    _partition
                FROM {kafka_table}"
            ),
        )
        .await;

        let mut client = service.client().await;
        let inspector: BaseConsumer = ClientConfig::new()
            .set("bootstrap.servers", &hosts)
            .set("group.id", &isolated_group)
            .create()
            .expect("failed to create Kafka offset inspector");

        let high0 = high_watermark(&inspector, &isolated_topic);
        let record_id = Uuid::new_v4().to_string();
        client
            .ingest_billing_usage(IngestBillingUsageRequest {
                records: vec![record(&record_id, FIRST_EVENT_TIMESTAMP_MS)],
            })
            .await
            .expect("the first ingest failed");
        let high1 = high_watermark(&inspector, &isolated_topic);
        assert_eq!(
            high1,
            high0 + 1,
            "expected first ingest to advance isolated topic {isolated_topic} by one offset"
        );
        let first_offset = high0;

        tokio::time::sleep(Duration::from_millis(50)).await;
        client
            .ingest_billing_usage(IngestBillingUsageRequest {
                records: vec![record(&record_id, FIRST_EVENT_TIMESTAMP_MS)],
            })
            .await
            .expect("the retried ingest failed");
        let high2 = high_watermark(&inspector, &isolated_topic);
        assert_eq!(
            high2,
            high1 + 1,
            "expected retried ingest to advance isolated topic {isolated_topic} by one offset"
        );
        let second_offset = high1;

        // Wait until ClickHouse's Kafka ingestion group commits past both produced offsets
        // (confirming both records flushed through the MVs regardless of early background merges).
        let arrival_query = format!(
            "SELECT count() FROM {table} WHERE record_id = '{record_id}' AND timestamp = toDateTime64('2024-06-15 00:00:00', 6, 'UTC')"
        );
        let deadline = Instant::now() + Duration::from_secs(120);
        let mut last_committed: Option<i64> = None;
        let mut last_observed_count: Option<u64> = None;
        loop {
            last_committed = group_committed_offset(&inspector, &isolated_topic);
            let raw_count = clickhouse(&http, &clickhouse_url, &arrival_query).await;
            let observed_count = raw_count
                .trim()
                .parse::<u64>()
                .unwrap_or_else(|err| panic!("unexpected ClickHouse count {raw_count:?}: {err}"));
            last_observed_count = Some(observed_count);
            if downstream_fence_satisfied(last_committed, second_offset, observed_count) {
                break;
            }
            assert!(
                Instant::now() < deadline,
                "timed out waiting for ClickHouse group {isolated_group} to commit past both offsets \
                 (first_offset={first_offset}, second_offset={second_offset}, \
                 last_committed={last_committed:?}, last_observed_count={last_observed_count:?})"
            );
            tokio::time::sleep(Duration::from_millis(500)).await;
        }

        // Bind both committed offsets to the expected record_id and timestamp via the append-only
        // witness table before accepting delivery.
        let witness_tsv = clickhouse(
            &http,
            &clickhouse_url,
            &format!(
                "SELECT _offset, record_id, toString(timestamp) FROM {witness_table} \
                 WHERE _partition = 0 AND _offset IN ({first_offset}, {second_offset}) \
                 ORDER BY _offset FORMAT TSV"
            ),
        )
        .await;
        let witness_rows = parse_witness_rows(&witness_tsv)
            .unwrap_or_else(|msg| panic!("{msg} (raw={witness_tsv:?})"));
        verify_witness_offsets(
            &witness_rows,
            first_offset,
            second_offset,
            &record_id,
            EXPECTED_TIMESTAMP,
        )
        .unwrap_or_else(|msg| panic!("{msg}"));

        clickhouse(
            &http,
            &clickhouse_url,
            &format!("OPTIMIZE TABLE {table} FINAL"),
        )
        .await;
        // No FINAL: after OPTIMIZE the stored rows themselves must be collapsed.
        let canonical = clickhouse(
            &http,
            &clickhouse_url,
            &format!(
                "SELECT toString(timestamp) FROM {table} WHERE record_id = '{record_id}' FORMAT TSV"
            ),
        )
        .await;
        let canonical: Vec<&str> = canonical.lines().collect();

        assert_single_canonical_row(&canonical).unwrap_or_else(|msg| {
            panic!("{msg} (first_offset={first_offset}, second_offset={second_offset})")
        });
    })
    .catch_unwind()
    .await;

    clickhouse_best_effort(
        &http,
        &clickhouse_url,
        &format!("DROP VIEW IF EXISTS {witness_mv}"),
    )
    .await;
    clickhouse_best_effort(
        &http,
        &clickhouse_url,
        &format!("DROP VIEW IF EXISTS {mv_table}"),
    )
    .await;
    clickhouse_best_effort(
        &http,
        &clickhouse_url,
        &format!("DROP TABLE IF EXISTS {kafka_table}"),
    )
    .await;
    clickhouse_best_effort(
        &http,
        &clickhouse_url,
        &format!("DROP TABLE IF EXISTS {witness_table}"),
    )
    .await;
    delete_isolated_topic(&hosts, &isolated_topic).await;
    service.stop().await;

    if let Err(payload) = outcome {
        resume_unwind(payload);
    }
}

#[test]
fn downstream_fence_and_canonical_row_contract() {
    let first_offset = 0;
    let second_offset = 1;
    let record_id = "rec-dedup-1";

    // Second delivery delayed until after the first row is visible: fence must stay closed.
    assert!(!downstream_fence_satisfied(None, second_offset, 1));
    assert!(!downstream_fence_satisfied(
        Some(first_offset + 1),
        second_offset,
        1
    ));

    // Both offsets committed with already-merged single row or two unmerged rows: fence opens.
    assert!(downstream_fence_satisfied(
        Some(second_offset + 1),
        second_offset,
        1
    ));
    assert!(downstream_fence_satisfied(
        Some(second_offset + 1),
        second_offset,
        2
    ));
    assert!(!downstream_fence_satisfied(
        Some(second_offset + 1),
        second_offset,
        0
    ));

    // Per-offset witness binding: both offsets must match expected record_id and timestamp.
    let valid_tsv = format!(
        "{first_offset}\t{record_id}\t{EXPECTED_TIMESTAMP}\n{second_offset}\t{record_id}\t{EXPECTED_TIMESTAMP}\n"
    );
    let valid_rows = parse_witness_rows(&valid_tsv).unwrap();
    assert!(verify_witness_offsets(
        &valid_rows,
        first_offset,
        second_offset,
        record_id,
        EXPECTED_TIMESTAMP,
    )
    .is_ok());

    // Malformed / missing second message (e.g. skipped or failed parse): must fail even if
    // the first row already landed and committed offset advanced.
    let missing_second =
        parse_witness_rows(&format!("{first_offset}\t{record_id}\t{EXPECTED_TIMESTAMP}\n"))
            .unwrap();
    assert!(verify_witness_offsets(
        &missing_second,
        first_offset,
        second_offset,
        record_id,
        EXPECTED_TIMESTAMP,
    )
    .is_err());

    // Mismatched second record_id or timestamp: must fail.
    let wrong_record_id = parse_witness_rows(&format!(
        "{first_offset}\t{record_id}\t{EXPECTED_TIMESTAMP}\n{second_offset}\tother-record\t{EXPECTED_TIMESTAMP}\n"
    ))
    .unwrap();
    assert!(verify_witness_offsets(
        &wrong_record_id,
        first_offset,
        second_offset,
        record_id,
        EXPECTED_TIMESTAMP,
    )
    .is_err());

    let wrong_timestamp = parse_witness_rows(&format!(
        "{first_offset}\t{record_id}\t{EXPECTED_TIMESTAMP}\n{second_offset}\t{record_id}\t2024-06-16 00:00:00.000000\n"
    ))
    .unwrap();
    assert!(verify_witness_offsets(
        &wrong_timestamp,
        first_offset,
        second_offset,
        record_id,
        EXPECTED_TIMESTAMP,
    )
    .is_err());

    // Malformed TSV payload from witness query: must fail.
    assert!(parse_witness_rows("not-an-offset\trec\t2024-06-15 00:00:00.000000\n").is_err());
    assert!(parse_witness_rows("1\tonly-two-cols\n").is_err());

    // Real duplicate surviving OPTIMIZE must fail the canonical single-row assertion.
    assert!(assert_single_canonical_row(&[EXPECTED_TIMESTAMP]).is_ok());
    assert!(assert_single_canonical_row(&[EXPECTED_TIMESTAMP, EXPECTED_TIMESTAMP]).is_err());
}
