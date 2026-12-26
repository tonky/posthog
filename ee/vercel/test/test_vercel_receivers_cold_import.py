import os
import sys
import subprocess

from django.conf import settings
from django.test import TransactionTestCase

_COLD_RUNNER = """
import os
import sys
from unittest.mock import MagicMock, patch

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "posthog.settings")
import django
from django.conf import settings as dj_settings

dj_settings.DATABASES["default"]["NAME"] = os.environ["TEST_DB_NAME"]
django.setup()

from django.db import transaction
from django.test import override_settings

from posthog.models import Organization, Team, User
from posthog.models.integration import Integration
from posthog.models.organization_integration import OrganizationIntegration

from products.feature_flags.backend.models.feature_flag import FeatureFlag


def _mock_vercel_http(*args, **kwargs):
    path = kwargs.get("path") or kwargs.get("url") or (str(args[1]) if len(args) > 1 else "")
    resp = MagicMock()
    resp.status_code = 200
    resp.text = "{}"
    if "/v2/oauth/access_token" in path:
        resp.json.return_value = {"access_token": "tok_test", "expires_in": 3600}
    else:
        resp.json.return_value = {"id": "ok"}
    resp.raise_for_status.return_value = None
    return resp


def _call_method_and_path(call):
    method = str(call.args[0] if len(call.args) > 0 else call.kwargs.get("method", "")).upper()
    path = str(call.args[1] if len(call.args) > 1 else call.kwargs.get("path") or call.kwargs.get("url") or "")
    return method, path


case = sys.argv[1]
with override_settings(
    VERCEL_CLIENT_INTEGRATION_ID="cid",
    VERCEL_CLIENT_INTEGRATION_SECRET="csec",
):
    with transaction.atomic():
        org = Organization.objects.create(name=f"Vercel Cold Org {case}")
        team = Team.objects.create(organization=org, name=f"Vercel Cold Team {case}")
        user = User.objects.create(email=f"vercel-cold-{case}@posthog.com")

        if case == "team_save":
            OrganizationIntegration.objects.create(
                organization=org,
                kind=OrganizationIntegration.OrganizationIntegrationKind.VERCEL,
                integration_id="icfg_team_save",
                config={},
            )
            resource = Integration.objects.create(
                team=team,
                kind=Integration.IntegrationKind.VERCEL,
                integration_id=str(team.pk),
                config={"productId": "posthog", "name": "Test Resource"},
            )
            with patch("posthog.egress.vercel.vercel_request", side_effect=_mock_vercel_http) as mock_vr:
                assert "ee.vercel.integration" not in sys.modules
                FeatureFlag.objects.create(team=team, key="cold-save-flag", created_by=user)
            assert "ee.vercel.integration" in sys.modules
            calls = [_call_method_and_path(c) for c in mock_vr.call_args_list]
            expected = f"/v1/installations/icfg_team_save/resources/{resource.pk}/experimentation/items"
            assert any(m == "POST" and p == expected for m, p in calls), f"expected POST {expected} in {calls}"

        elif case == "team_delete":
            flag = FeatureFlag.objects.create(team=team, key="cold-del-flag", created_by=user)
            OrganizationIntegration.objects.create(
                organization=org,
                kind=OrganizationIntegration.OrganizationIntegrationKind.VERCEL,
                integration_id="icfg_team_del",
                config={},
            )
            resource = Integration.objects.create(
                team=team,
                kind=Integration.IntegrationKind.VERCEL,
                integration_id=str(team.pk),
                config={"productId": "posthog", "name": "Test Resource"},
            )
            flag_pk = flag.pk
            with patch("posthog.egress.vercel.vercel_request", side_effect=_mock_vercel_http) as mock_vr:
                assert "ee.vercel.integration" not in sys.modules
                flag.delete()
            assert "ee.vercel.integration" in sys.modules
            calls = [_call_method_and_path(c) for c in mock_vr.call_args_list]
            expected = f"/v1/installations/icfg_team_del/resources/{resource.pk}/experimentation/items/flag_{flag_pk}"
            assert any(m == "DELETE" and p == expected for m, p in calls), f"expected DELETE {expected} in {calls}"

        elif case == "org_only_save":
            OrganizationIntegration.objects.create(
                organization=org,
                kind=OrganizationIntegration.OrganizationIntegrationKind.VERCEL,
                integration_id="icfg_org_save",
                config={},
            )
            assert not Integration.objects.filter(team=team, kind=Integration.IntegrationKind.VERCEL).exists()
            with patch("posthog.egress.vercel.vercel_request", side_effect=_mock_vercel_http) as mock_vr:
                assert "ee.vercel.integration" not in sys.modules
                FeatureFlag.objects.create(team=team, key="cold-org-save-flag", created_by=user)
            assert "ee.vercel.integration" in sys.modules
            resource = Integration.objects.get(team=team, kind=Integration.IntegrationKind.VERCEL)
            calls = [_call_method_and_path(c) for c in mock_vr.call_args_list]
            expected_import = f"/v1/installations/icfg_org_save/resources/{resource.pk}"
            expected_sync = f"/v1/installations/icfg_org_save/resources/{resource.pk}/experimentation/items"
            assert any(m == "PUT" and p == expected_import for m, p in calls), f"expected PUT {expected_import} in {calls}"
            assert any(m == "POST" and p == expected_sync for m, p in calls), f"expected POST {expected_sync} in {calls}"

        elif case == "org_only_delete":
            flag = FeatureFlag.objects.create(team=team, key="cold-org-del-flag", created_by=user)
            OrganizationIntegration.objects.create(
                organization=org,
                kind=OrganizationIntegration.OrganizationIntegrationKind.VERCEL,
                integration_id="icfg_org_del",
                config={},
            )
            with patch("posthog.egress.vercel.vercel_request", side_effect=_mock_vercel_http) as mock_vr:
                assert "ee.vercel.integration" not in sys.modules
                flag.delete()
            assert not Integration.objects.filter(team=team, kind=Integration.IntegrationKind.VERCEL).exists()
            assert not mock_vr.called
            assert "ee.vercel.integration" not in sys.modules

        else:
            raise ValueError(f"unknown case: {case}")

        transaction.set_rollback(True)
"""


class TestVercelReceiversColdImport(TransactionTestCase):
    """Verifies Vercel receiver behaviour in clean interpreters where `ee.vercel.integration` is unloaded."""

    def _run_case(self, case: str) -> None:
        env = {**os.environ, "TEST_DB_NAME": str(settings.DATABASES["default"]["NAME"])}
        result = subprocess.run(
            [sys.executable, "-c", _COLD_RUNNER, case],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, (
            f"cold Vercel case '{case}' failed:\nSTDOUT:\n{result.stdout[-1500:]}\nSTDERR:\n{result.stderr[-2000:]}"
        )

    def test_team_with_vercel_resource_syncs_on_save(self) -> None:
        self._run_case("team_save")

    def test_team_with_vercel_resource_syncs_on_delete(self) -> None:
        self._run_case("team_delete")

    def test_org_only_installation_autocreates_on_save(self) -> None:
        self._run_case("org_only_save")

    def test_org_only_installation_does_not_autocreate_on_delete(self) -> None:
        self._run_case("org_only_delete")
