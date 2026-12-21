#!/usr/bin/env python3
"""Compare a built image contract with the current published minor contract."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

PLATFORM = re.compile(r"^linux/(amd64|arm64)$")
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def _validate(name: str, data: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return [f"{name} contract root must be an object"]
    if type(data.get("schemaVersion")) is not int or data.get("schemaVersion") != 2:
        errors.append(f"{name} schemaVersion must be integer 2")
    if not isinstance(data.get("platform"), str) or not PLATFORM.fullmatch(
        data["platform"]
    ):
        errors.append(f"{name} platform is invalid")
    if not isinstance(data.get("phpVersion"), str) or not SEMVER.fullmatch(
        data["phpVersion"]
    ):
        errors.append(f"{name} phpVersion is invalid")
    for field in ("packages", "modules"):
        value = data.get(field)
        if (
            not isinstance(value, list)
            or not all(isinstance(item, str) and item for item in value)
            or value != sorted(set(value))
        ):
            errors.append(f"{name} {field} must be a sorted unique string list")
    evidence = data.get("packageEvidence")
    expected_arch = {"linux/amd64": "x86_64", "linux/arm64": "aarch64"}.get(data.get("platform"))
    if (not isinstance(evidence, list) or not evidence or
        any(not isinstance(row, dict) or set(row) != {"name", "version", "architecture"} or
            any(not isinstance(row.get(k), str) or not row[k] for k in ("name", "version", "architecture")) or
            row.get("architecture") not in {expected_arch, "noarch"} for row in evidence)):
        errors.append(f"{name} package evidence is invalid")
    elif [row["name"] for row in evidence] != data.get("packages"):
        errors.append(f"{name} package evidence names do not match packages")
    iconv = data.get("iconv")
    if not isinstance(iconv, dict) or tuple(iconv) != ("implementation", "version"):
        errors.append(f"{name} iconv contract is invalid")
    elif not all(isinstance(iconv.get(field), str) and iconv[field] for field in iconv):
        errors.append(f"{name} iconv values are invalid")
    if type(data.get("fpmConfigValid")) is not bool:
        errors.append(f"{name} fpmConfigValid must be boolean")
    return errors


def package_fingerprint(contract):
    rows = json.dumps(contract["packageEvidence"], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(rows.encode()).hexdigest()


def compare(baseline: Any, candidate: Any, expected_minor: str, approved: tuple = (), *, version_order=None, reviewed_migrations=()) -> list[str]:
    errors = _validate("baseline", baseline) + _validate("candidate", candidate)
    if errors:
        return errors
    if not re.fullmatch(r"8\.[2-5]", expected_minor):
        return errors + ["expected minor is invalid"]
    if tuple(map(int, candidate["phpVersion"].split("."))) < tuple(map(int, baseline["phpVersion"].split("."))):
        errors.append("PHP patch downgrade")
    reviewed = any(
        # A legacy review covers only an unchanged PHP patch.
        migration.get("fromPhpVersion", migration["phpVersion"]) == baseline["phpVersion"]
        and migration["phpVersion"] == candidate["phpVersion"]
        and migration["platform"] == baseline["platform"] == candidate["platform"]
        and migration["before"] == package_fingerprint(baseline)
        and migration["after"] == package_fingerprint(candidate)
        for migration in reviewed_migrations
    ) and version_order is not None
    if version_order is not None and not reviewed:
        def alpine_branch(contract):
            release = next((r["version"] for r in contract["packageEvidence"] if r["name"] == "alpine-release"), "")
            match = re.fullmatch(r"(\d+\.\d+)\.\d+-r\d+", release)
            return match.group(1) if match else None
        branch = alpine_branch(baseline)
        if branch is None or branch != alpine_branch(candidate):
            errors.append("automatic APK updates require the same stable Alpine branch")
    if baseline["platform"] != candidate["platform"]:
        errors.append("platform mismatch")
    for name, row in (("baseline", baseline), ("candidate", candidate)):
        if not row["phpVersion"].startswith(expected_minor + "."):
            errors.append(f"{name} PHP minor mismatch")
    if baseline["packages"] != candidate["packages"] and not reviewed:
        removed = sorted(set(baseline["packages"]) - set(candidate["packages"]))
        added = sorted(set(candidate["packages"]) - set(baseline["packages"]))
        errors.append(f"package set drift: removed={removed}, added={added}")
    if baseline["packageEvidence"] != candidate["packageEvidence"]:
        old = {row["name"]: row for row in baseline["packageEvidence"]}
        changed = []
        for row in candidate["packageEvidence"]:
            prior = old.get(row["name"])
            if prior == row:
                continue
            if prior is None and reviewed:
                continue
            transition = (row["name"], (prior or {}).get("version"), row["version"], row["architecture"])
            forward = False
            if prior and prior["architecture"] == row["architecture"] and version_order is not None:
                forward = version_order(prior["version"], row["version"]) == "<"
            if not prior or prior["architecture"] != row["architecture"] or ((not forward) if version_order is not None else transition not in approved):
                changed.append({"name": row["name"], "before": prior, "after": row})
        if changed:
            errors.append(f"package version/architecture drift (requires review): {changed}")
    if baseline["modules"] != candidate["modules"]:
        removed = sorted(set(baseline["modules"]) - set(candidate["modules"]))
        added = sorted(set(candidate["modules"]) - set(baseline["modules"]))
        errors.append(f"PHP module set drift: removed={removed}, added={added}")
    if baseline["iconv"] != candidate["iconv"]:
        errors.append("iconv runtime contract drift")
    if candidate["fpmConfigValid"] is not True:
        errors.append("candidate FPM configuration is invalid")
    return errors


def load_approved_transitions(path: Path) -> tuple:
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or set(data) != {"schemaVersion", "transitions"} or type(data["schemaVersion"]) is not int or data["schemaVersion"] != 1 or not isinstance(data["transitions"], list):
        raise ValueError("invalid APK transition policy")
    result = []
    for row in data["transitions"]:
        if not isinstance(row, dict) or set(row) != {"name", "from", "to", "architectures", "evidence", "reason"}:
            raise ValueError("invalid APK transition record")
        if not all(isinstance(row[k], str) and row[k] for k in ("name", "from", "to", "evidence", "reason")):
            raise ValueError("empty APK transition field")
        if not re.fullmatch(r"[a-z0-9][a-z0-9+_.-]*", row["name"]) or not all(re.fullmatch(r"[0-9][A-Za-z0-9._+~-]*-r[0-9]+", row[k]) for k in ("from", "to")) or row["from"] == row["to"]:
            raise ValueError("invalid exact APK package/version transition")
        if not isinstance(row["architectures"], list) or not row["architectures"] or any(arch not in ("x86_64", "aarch64", "noarch") for arch in row["architectures"]):
            raise ValueError("invalid APK transition architectures")
        if not re.fullmatch(r"https://gitlab\.alpinelinux\.org/alpine/aports/-/commit/[0-9a-f]{40}", row["evidence"]):
            raise ValueError("APK transition needs exact official source commit evidence")
        result.extend((row["name"], row["from"], row["to"], arch) for arch in row["architectures"])
    if len(result) != len(set(result)):
        raise ValueError("duplicate APK transition")
    return tuple(result)


def apk_version_order(image: str, platform: str):
    """Use the candidate's APK implementation, never lexicographic/SemVer ordering.

    Freeze the local image ID before invoking it; comparison is offline and read-only.
    """
    image_id = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", image], text=True).strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise ValueError("invalid local comparison image ID")
    def order(old: str, new: str) -> str:
        if not all(re.fullmatch(r"[0-9][A-Za-z0-9._+~-]*-r[0-9]+", v) for v in (old, new)):
            raise ValueError("invalid APK version")
        result = subprocess.check_output([
            "docker", "run", "--rm", "--network=none", "--read-only", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--platform", platform,
            "--entrypoint", "apk", image_id, "version", "-t", old, new,
        ], text=True, timeout=30).strip()
        if result not in ("<", "=", ">"):
            raise ValueError("invalid APK comparison result")
        return result
    return order


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline")
    parser.add_argument("candidate")
    parser.add_argument("expected_minor")
    parser.add_argument("--approved-apk-transitions", type=Path, help="Explicit reviewed exact version transitions; default rejects all drift")
    parser.add_argument("--allow-apk-upgrades-with-image", help="Allow forward APK versions on the same Alpine branch; use this local candidate image for native APK ordering")
    parser.add_argument("--reviewed-alpine-migrations", type=Path, help="Reviewed before/after package inventories for specific PHP versions and platforms")
    args = parser.parse_args()
    baseline = json.loads(Path(args.baseline).read_text())
    candidate = json.loads(Path(args.candidate).read_text())
    approved = load_approved_transitions(args.approved_apk_transitions) if args.approved_apk_transitions else ()
    order = apk_version_order(args.allow_apk_upgrades_with_image, candidate["platform"]) if args.allow_apk_upgrades_with_image else None
    migrations = json.loads(args.reviewed_alpine_migrations.read_text()) if args.reviewed_alpine_migrations else []
    errors = compare(baseline, candidate, args.expected_minor, approved, version_order=order, reviewed_migrations=migrations)
    if errors:
        for error in errors:
            print(f"image contract rejected: {error}")
        return 1
    before = {row["name"]: row for row in baseline["packageEvidence"]}
    for row in candidate["packageEvidence"]:
        if row["name"] not in before:
            print(f"accepted_apk_addition={row['name']} {row['version']} ({row['architecture']})")
        elif before[row["name"]] != row:
            print(f"accepted_apk_transition={row['name']} {before[row['name']]['version']} -> {row['version']} ({row['architecture']})")
    print(
        f"image_contract=PASS minor={args.expected_minor} platform={candidate['platform']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
