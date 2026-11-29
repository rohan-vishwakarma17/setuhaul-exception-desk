"""Deployment failures must stop the command without publishing partial configuration."""
from subprocess import CompletedProcess
from unittest.mock import patch

import pytest

from scripts import deploy


@pytest.mark.parametrize("failure", ["environment", "deployment", None])
def test_vercel_failure_is_not_reported_as_success(failure, tmp_path):
    project = tmp_path / ".vercel"
    project.mkdir()
    (project / "project.json").write_text("{}")
    env = {"SUPABASE_URL": "https://example.supabase.co", "SETUHAUL_JWT_SECRET_PROD": "test-only",
           "CRON_SECRET": "test-only", "SUPABASE_PUBLISHABLE_KEY": "test-public"}
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        bad = ((failure == "environment" and "add" in args)
               or (failure == "deployment" and "deploy" in args))
        return CompletedProcess(args, 1 if bad else 0, stdout="", stderr="simulated failure" if bad else "")

    with patch.object(deploy, "ROOT", tmp_path), patch.object(deploy, "dotenv", return_value=env), \
            patch.object(deploy, "urls", return_value=("test-session", "test-app", "test-password")), \
            patch.object(deploy.subprocess, "run", side_effect=run):
        if failure:
            with pytest.raises(SystemExit):
                deploy.vercel()
        else:
            deploy.vercel()

    if failure == "environment":
        assert not any("deploy" in command for command in calls)
    else:
        assert any("deploy" in command for command in calls)
