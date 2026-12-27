#!/usr/bin/env python3
"""Structural pins for the release wiring in `.github/workflows/`.

Two gaps here were invisible without a real tag: a tag push did not match
ci.yml's `branches:` filter, so publishing a build ran no tests at all, and the
attached binaries shipped with nothing to verify them against. Both are pinned
here, because neither repo test nor `./scripts/test.sh` executes a workflow — a
deleted `needs:` or a dropped `SHA256SUMS.txt` step would only surface as a bad
release.

Reads only; nothing here talks to GitHub.
"""
import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
CI_WORKFLOW = WORKFLOWS / "ci.yml"
RELEASE_WORKFLOW = WORKFLOWS / "release.yml"
RELEASING_DOC = REPO_ROOT / "docs" / "releasing.md"

GATE_JOB = "gate-tests"
GATE_JOBS = ("gate-tests", "gate-tests-windows", "gate-tests-macos")
BUILD_JOBS = ("appimage", "windows-exe")
SHARED_TIER = "python -m pytest tests/shared tests/linux -q"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _load(path: Path) -> dict:
    doc = yaml.safe_load(_read(path))
    # YAML 1.1 reads the bare `on:` key as the boolean True.
    doc["on"] = doc.get("on") or doc.get(True)
    return doc


class TestCiTriggersOnTags:
    def test_a_tag_push_runs_the_test_matrix(self):
        """`branches:` does not match tags; the explicit `tags:` key does."""
        on = _load(CI_WORKFLOW)["on"]
        assert "v*" in on["push"]["tags"], (
            "tag pushes no longer run ci.yml, so a release can publish untested")

    def test_the_matrix_still_runs_on_branches_and_prs(self):
        on = _load(CI_WORKFLOW)["on"]
        assert on["push"]["branches"] == ["**"]
        assert "pull_request" in on


class TestReleaseIsGated:
    def test_the_gate_runs_the_shared_tier(self):
        jobs = _load(RELEASE_WORKFLOW)["jobs"]
        assert GATE_JOB in jobs, "the release gate job is gone"
        runs = [s["run"] for s in jobs[GATE_JOB]["steps"] if "run" in s]
        assert any(SHARED_TIER in r for r in runs), (
            f"{GATE_JOB} no longer runs `{SHARED_TIER}`")

    def test_both_build_jobs_need_the_gate(self):
        jobs = _load(RELEASE_WORKFLOW)["jobs"]
        for job in BUILD_JOBS:
            needs = jobs[job].get("needs") or []
            if isinstance(needs, str):
                needs = [needs]
            for gate in GATE_JOBS:
                assert gate in needs, (
                    f"{job} can attach binaries without {gate} passing")

    def test_every_checkout_uses_the_release_tag_ref(self):
        jobs = _load(RELEASE_WORKFLOW)["jobs"]
        for job_name, job in jobs.items():
            for step in job.get("steps", []):
                if str(step.get("uses", "")).startswith("actions/checkout@"):
                    ref = str(step.get("with", {}).get("ref", ""))
                    assert "github.event.inputs.tag_name" in ref, (
                        f"{job_name} checks out the dispatch branch, not the tag")

    def test_the_gate_verifies_tag_matches_package_version(self):
        jobs = _load(RELEASE_WORKFLOW)["jobs"]
        text = yaml.safe_dump(jobs[GATE_JOB])
        assert "voice_transcriber.__version__" in text
        assert "Validate tag matches the app version" in text

    def test_assets_are_uploaded_to_a_draft_and_published_only_after_checksums(self):
        jobs = _load(RELEASE_WORKFLOW)["jobs"]
        draft = jobs.get("create-draft") or {}
        assert draft, "no draft-release job"
        assert "--draft" in yaml.safe_dump(draft)
        publish = jobs.get("publish") or {}
        needs = publish.get("needs") or []
        if isinstance(needs, str):
            needs = [needs]
        assert "checksums" in needs, "publish can happen before checksums are uploaded"
        assert "--draft=false" in yaml.safe_dump(publish)


class TestGhKnowsTheRepository:
    def test_a_job_without_a_checkout_names_the_repository(self):
        """`gh release` reads the repo from the git remote unless GH_REPO is set."""
        for name, job in _load(RELEASE_WORKFLOW)["jobs"].items():
            steps = job.get("steps", [])
            if any(str(s.get("uses", "")).startswith("actions/checkout@") for s in steps):
                continue
            if any("gh release" in str(s.get("run", "")) for s in steps):
                assert "GH_REPO" in job.get("env", {}), f"{name} cannot find the repo"


class TestReleaseIsChecksummed:
    def test_a_job_writes_sha256sums_over_the_attached_binaries(self):
        jobs = _load(RELEASE_WORKFLOW)["jobs"]
        job = jobs.get("checksums")
        assert job, "the checksum job is gone, so releases ship unverifiable"
        text = yaml.safe_dump(job)
        assert "sha256sum" in text and "SHA256SUMS.txt" in text
        # The binaries are built on two runners, so it has to run after both.
        needs = job.get("needs") or []
        assert set(BUILD_JOBS) <= set(needs), (
            "the checksum job must depend on every build job it hashes")
        assert job["runs-on"].startswith("ubuntu"), "sha256sum needs the ubuntu runner"

    def test_the_checksum_file_is_uploaded_as_a_release_asset(self):
        jobs = _load(RELEASE_WORKFLOW)["jobs"]
        scans = [
            str(s.get("run", "")) for s in jobs["checksums"]["steps"]
        ]
        uploads = [r for r in scans if "gh release upload" in r]
        assert uploads, "SHA256SUMS.txt is written but never attached"
        assert "SHA256SUMS.txt" in uploads[-1]
        assert "sha256sum -c" in " ".join(scans), (
            "checksums are never verified before publishing")

    def test_every_action_stays_pinned_to_a_full_sha(self):
        """No floating tags and no unpinned new action can sneak in."""
        for path in (CI_WORKFLOW, RELEASE_WORKFLOW):
            for line in _read(path).splitlines():
                if "uses:" in line and not line.strip().startswith("#"):
                    ref = line.split("uses:", 1)[1].split("#")[0].strip()
                    sha = ref.split("@", 1)[1]
                    assert re.fullmatch(r"[0-9a-f]{40}", sha), (
                        f"{path.name}: `{ref}` is not pinned to a full SHA")
                    assert re.search(r"@[0-9a-f]{40} # v", line), (
                        f"{path.name}: pinned ref lacks a `# vX` comment")


class TestReleasingDocMatches:
    def test_the_doc_names_the_checksum_asset_and_the_right_count(self):
        doc = _read(RELEASING_DOC)
        assert "SHA256SUMS.txt" in doc, "the runbook never mentions the checksum asset"
        assert "sha256sum -c" in doc, "the runbook does not say how to verify a download"
        expected = re.search(r"Expect exactly \*\*(\w+)\*\* assets", doc).group(1)
        listed = doc.split("Expect exactly", 1)[1].split("plus GitHub's own", 1)[0]
        rows = re.findall(r"^\| `([^`]+)` \|", listed, re.MULTILINE)
        assert rows, "the asset table is gone"
        words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                 "six": 6, "seven": 7, "eight": 8}
        assert words[expected] == len(rows), (
            f"the doc promises {expected} assets but lists {len(rows)}: {rows}")
        assert any("SHA256SUMS" in r for r in rows)

    def test_the_doc_mentions_the_gate(self):
        assert GATE_JOB in _read(RELEASING_DOC), (
            "the runbook does not tell a maintainer the release is gated")
