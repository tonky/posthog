#!/usr/bin/env node
// Zero-Python Kafka topic creator for Node.js test shards (uses `nisshi` CLI).
// Mirrors showcase/scripts/create_test_kafka_topics.py exactly.

import { execFile } from "node:child_process";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);

const BASE_TOPICS = [
  "clickhouse_events_json",
  "exceptions_ingestion",
  "events_plugin_ingestion",
  "events_plugin_ingestion_overflow",
  "events_plugin_ingestion_historical",
  "clickhouse_person",
  "clickhouse_person_unique_id",
  "clickhouse_person_distinct_id",
  "clickhouse_performance_events",
  "plugin_log_entries",
  "events_dead_letter_queue",
  "clickhouse_groups",
  "clickhouse_ingestion_warnings",
  "clickhouse_app_metrics",
  "clickhouse_app_metrics2",
  "clickhouse_metrics_time_to_see_data",
  "clickhouse_person_override",
  "log_entries",
  "log_entries_v2_test",
  "clickhouse_hog_invocation_results",
  "clickhouse_message_assets",
  "clickhouse_heatmap_events",
  "clickhouse_ai_events_json",
  "clickhouse_flag_evaluations",
  "session_recording_events",
  "clickhouse_session_replay_events",
  "clickhouse_session_replay_features",
  "clickhouse_session_recording_events",
  "clickhouse_error_tracking_issue_fingerprint",
  "clickhouse_error_tracking_fingerprint_issue_state",
  "clickhouse_error_tracking_issue_fingerprint_embeddings",
  "clickhouse_document_embeddings",
  "document_embeddings_input",
  "document_embedding_results",
  "cdp_internal_events",
  "cdp_backfill_events",
  "cohort_membership_changed",
  "cdp_data_warehouse_source_table",
  "data_warehouse_source_webhooks",
  "data_warehouse_source_webhooks_dlq",
  "clickhouse_tophog",
  "clickhouse_billing_usage_records",
  "distinct_id_usage_events_json",
  "clickhouse_property_values",
  "clickhouse_precalculated_person_properties",
  "clickhouse_prefiltered_events",
  "notification_events",
  "signals_report_completed",
  "flags_cache_invalidation",
  "flags_cache_invalidation_dlq",
  "warehouse_person_property_updates",
  "warehouse_person_property_updates_dlq",
  "logs_ingestion",
  "logs_ingestion_dlq",
  "ingestion-traces",
  "ingestion-traces-dlq",
];

const __dirname = dirname(fileURLToPath(import.meta.url));
const UPSTREAM_TOPICS = resolve(__dirname, "../../docker/kafka/topics.txt");

function listedTopics() {
  const lines = readFileSync(UPSTREAM_TOPICS, "utf8").split(/\r?\n/);
  const out = new Set();
  for (const raw of lines) {
    const line = raw.trim();
    if (line && !line.startsWith("#")) out.add(line);
  }
  return out;
}

function workerTopics(worker) {
  const listed = listedTopics();
  const all = new Set([...listed, ...BASE_TOPICS]);
  const suffix = "_test" + (worker ? `_${worker}` : "");
  const out = new Set(listed);
  for (const t of all) out.add(`${t}${suffix}`);
  return [...out].sort();
}

function parseArgs(argv) {
  let worker = null;
  let broker = (process.env.KAFKA_HOSTS || "").split(",")[0] || "";
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--worker" && i + 1 < argv.length) {
      worker = argv[++i];
    } else if (argv[i] === "--broker" && i + 1 < argv.length) {
      broker = argv[++i];
    }
  }
  if (!broker) {
    console.error("no broker: pass --broker or set KAFKA_HOSTS");
    process.exit(2);
  }
  const brokerUrl = broker.includes("://") ? broker : `tcp://${broker}`;
  return { worker, broker, brokerUrl };
}

async function main() {
  const { worker, broker, brokerUrl } = parseArgs(process.argv.slice(2));
  let existing = new Set();
  try {
    const { stdout } = await execFileAsync("nisshi", [
      "topic",
      "list",
      "--broker",
      brokerUrl,
      "--output",
      "json",
    ]);
    const parsed = JSON.parse(stdout);
    if (Array.isArray(parsed)) {
      for (const item of parsed) {
        const name = typeof item === "string" ? item : item?.name || item?.topic;
        if (name) existing.add(name);
      }
    }
  } catch (err) {
    console.error(`Kafka broker ${broker} is unreachable: ${err.message}`);
    process.exit(1);
  }

  const missing = workerTopics(worker).filter((t) => !existing.has(t));
  if (missing.length === 0) return;

  let failed = 0;
  const concurrency = 16;
  let idx = 0;
  async function runOne() {
    while (idx < missing.length) {
      const topic = missing[idx++];
      try {
        await execFileAsync("nisshi", [
          "topic",
          "create",
          "--broker",
          brokerUrl,
          "--partitions",
          "1",
          "--silent",
          topic,
        ]);
      } catch (err) {
        const msg = `${err.stderr || ""} ${err.message || ""}`;
        if (!/already exists/i.test(msg)) {
          console.error(`Could not create topic ${topic}: ${msg.trim()}`);
          failed++;
        }
      }
    }
  }
  await Promise.all(Array.from({ length: Math.min(concurrency, missing.length) }, runOne));
  console.log(`Created ${missing.length - failed}/${missing.length} Kafka topics on ${broker}.`);
  if (failed > 0) process.exit(1);
}

main();
