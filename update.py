#!/usr/bin/env python3
"""Build a COPR SRPM from a checksum-verified upstream Clash Party RPM."""
from __future__ import annotations

import argparse
import configparser
import datetime as dt
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import time
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "work"
DIST = ROOT / "dist"
REPO = "mihomo-party-org/clash-party"
GITHUB = f"https://github.com/{REPO}"
COPR_URL = "https://copr.fedorainfracloud.org"
PACKAGE = "clash-party"
VERSION = re.compile(r"v(\d+\.\d+\.\d+)\Z")
EVR = re.compile(r"(\d+\.\d+\.\d+)-(\d+)(?:\..*)?\Z")
TERMINAL = {"succeeded", "failed", "canceled", "skipped"}
MAX_FAILED_ATTEMPTS = 3
SEP = "\x1f"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def yes(name):
    return os.environ.get(name, "").lower() == "true"


def run(*args, capture=False):
    # Commands never need API credentials. Avoid passing them down.
    env = {key: value for key, value in os.environ.items()
           if key not in {"COPR_CONFIG", "GITHUB_TOKEN"}}
    env["LC_ALL"] = "C"
    result = subprocess.run([str(a) for a in args], env=env, check=True,
                            text=True, stdout=subprocess.PIPE if capture else None)
    return result.stdout if capture else None


def latest_release():
    headers = {"Accept": "application/vnd.github+json",
               "User-Agent": "clash-party-copr-sync",
               "X-GitHub-Api-Version": "2022-11-28"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    with urlopen(Request(f"https://api.github.com/repos/{REPO}/releases/latest",
                         headers=headers), timeout=40) as response:
        data = json.load(response)
    return release_plan(data)


def release_plan(data):
    match = VERSION.fullmatch(data["tag_name"])
    require(match and not data["draft"] and not data["prerelease"],
            "Expected an official stable vX.Y.Z release.")
    version = match.group(1)
    name = f"clash-party-linux-{version}-x86_64.rpm"
    url = f"{GITHUB}/releases/download/v{version}/{name}"
    candidates = [a for a in data["assets"] if a["name"] == name]
    require(len(candidates) == 1, "Expected exactly one upstream x86_64 RPM.")
    asset = candidates[0]
    require(asset["state"] == "uploaded" and asset["browser_download_url"] == url,
            "RPM asset was not uploaded or its URL changed.")
    digest = asset.get("digest") or ""
    require(re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest),
            "GitHub asset has no SHA-256 digest. Inspect the release manually.")
    require(isinstance(asset["size"], int) and 0 < asset["size"] < 1_000_000_000,
            "Unexpected RPM asset size.")
    release = os.environ.get("PACKAGING_RELEASE", "1")
    require(re.fullmatch(r"[1-9][0-9]*", release), "PACKAGING_RELEASE must be a positive integer.")
    return {"version": version, "release": release, "asset_name": name,
            "asset_url": url, "sha256": digest.split(":")[1].lower(),
            "asset_size": asset["size"], "release_url": f"{GITHUB}/releases/tag/v{version}",
            "source_url": f"{GITHUB}/archive/refs/tags/v{version}.tar.gz"}


def copr_client():
    # Keep the full official INI config in a GitHub Secret; never print it.
    from copr.v3 import Client
    raw = os.environ.get("COPR_CONFIG", "")
    require(raw, "Missing COPR_CONFIG secret (copy the entire API config).")
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(raw)
    config = dict(parser["copr-cli"])
    require(config.get("copr_url", "").rstrip("/") == COPR_URL,
            "COPR_CONFIG must point to the Fedora COPR instance.")
    for key in ("login", "token", "username"):
        require(config.get(key), f"COPR_CONFIG missing {key}")
    config["copr_url"] = COPR_URL
    return Client(config)


def project():
    value = os.environ.get("COPR_PROJECT", "")
    require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value),
            "COPR_PROJECT must be your Fedora username/project (personal project).")
    return tuple(value.split("/"))


def version_key(version, release):
    return (*map(int, version.split(".")), int(release))


def decision(builds, target, retry_failed=False):
    # Dedicated project: do not start a second build if anything is in flight.
    for build in builds:
        if build["state"] not in TERMINAL:
            return False, f"Build {build['id']} is {build['state']}; wait for it instead."
    failed = 0
    for build in builds:
        source = build.get("source_package") or {}
        if source.get("name") != PACKAGE:
            continue
        match = EVR.fullmatch(source.get("version") or "")
        require(match, f"Unexpected COPR version format on build {build['id']}; review manually.")
        key = version_key(*match.groups())
        if build["state"] == "succeeded" and key >= target:
            return False, f"Build {build['id']} already published this version/release or newer."
        if build["state"] == "failed" and key == target:
            failed += 1
    if failed >= MAX_FAILED_ATTEMPTS and not retry_failed:
        raise RuntimeError("Automatic retry limit reached. Fix the cause, then run with retry_failed enabled.")
    return True, f"New build required (previous failed attempts: {failed})."


def check_copr(plan):
    client = copr_client()
    owner, name = project()
    # No package filter: this also works for a brand-new empty project.
    client.project_proxy.get(owner, name)
    builds = list(client.build_proxy.get_list(owner, name))
    return client, owner, name, decision(
        builds, version_key(plan["version"], plan["release"]), yes("RETRY_FAILED")
    )


def plan_step():
    WORK.mkdir(exist_ok=True)
    DIST.mkdir(exist_ok=True)
    plan = latest_release()
    if yes("PUBLISH"):
        require(yes("PUBLISH_ENABLED"), "Publishing disabled. Set COPR_PUBLISH_ENABLED=true after review.")
        _, _, _, (build, reason) = check_copr(plan)
    else:
        build, reason = True, "Dry run: generate and test locally; no COPR API writes."
    print(f"Upstream: {plan['version']} | {reason}")
    (WORK / "plan.json").write_text(json.dumps(plan, indent=2) + "\n")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            output.write(f"build={'true' if build else 'false'}\n")
    return build


def download(url, path, expected_sha=None, expected_size=None):
    sha = hashlib.sha256()
    count = 0
    tmp = path.with_suffix(path.suffix + ".part")
    try:
        with urlopen(Request(url, headers={"User-Agent": "clash-party-copr-sync"}),
                     timeout=90) as response, tmp.open("wb") as output:
            require(response.geturl().startswith("https://"), "Non-HTTPS download redirect.")
            for chunk in iter(lambda: response.read(1024 * 1024), b""):
                count += len(chunk)
                require(count < 1_000_000_000, "Download too large.")
                sha.update(chunk)
                output.write(chunk)
        result = sha.hexdigest()
        require(count > 0, "Empty download.")
        if expected_size is not None:
            require(count == expected_size, "Upstream RPM size mismatch.")
        if expected_sha is not None:
            require(result == expected_sha, "Upstream RPM SHA-256 mismatch.")
        tmp.replace(path)
        return result
    finally:
        tmp.unlink(missing_ok=True)


def spec_text(value):
    require(not any(ord(c) < 32 or ord(c) == 127 for c in value),
            "Unexpected control character in RPM metadata.")
    return value.replace("%", "%%")


class Rpm:
    """Read headers without installing the package or running scriptlets."""
    def __init__(self, path):
        self.path = path
        self.tags = set(run("rpm", "--querytags", capture=True).split())

    def qf(self, format_string):
        return run("rpm", "-qp", "--qf", format_string, self.path, capture=True)

    def tag(self, tag):
        if tag not in self.tags:
            return ""
        s = self.qf("%{" + tag + "}")
        return "" if s == "(none)" else s

    def array(self, *tags):
        if any(tag.split(":")[0] not in self.tags for tag in tags):
            return []
        qf = "[" + SEP.join("%{" + tag + "}" for tag in tags) + "\n]"
        s = self.qf(qf)
        if s.strip() in ("", "(none)"):
            return []
        rows = [line.split(SEP) for line in s.removesuffix("\n").split("\n")]
        require(all(len(row) == len(tags) for row in rows),
                "Malformed array or unsupported metadata in RPM: " + str(tags))
        return rows


# RPM dependency/scriptlet metadata. See rpm.org/docs/latest/manual/tags.
DEPENDENCY_TAGS = (
    ("Requires", "REQUIRE"), ("Provides", "PROVIDE"), ("Conflicts", "CONFLICT"),
    ("Obsoletes", "OBSOLETE"), ("Recommends", "RECOMMEND"),
    ("Suggests", "SUGGEST"), ("Supplements", "SUPPLEMENT"), ("Enhances", "ENHANCE"),
)
# rpmsenseFlags_e: ordinary script ordering qualifiers.
SCRIPT_DEP_FLAGS = {5: "posttrans", 7: "pretrans", 9: "pre", 10: "post",
                    11: "preun", 12: "postun", 13: "verify"}
SCRIPT_TAGS = (("pre", "PREIN"), ("post", "POSTIN"), ("preun", "PREUN"),
               ("postun", "POSTUN"), ("pretrans", "PRETRANS"),
               ("posttrans", "POSTTRANS"), ("preuntrans", "PREUNTRANS"),
               ("postuntrans", "POSTUNTRANS"), ("verifyscript", "VERIFYSCRIPT"))


def dependencies(rpm):
    result = set()
    for spec_tag, tag in DEPENDENCY_TAGS:
        for name, op, version, flags in rpm.array(tag + "NAME", tag + "FLAGS:depflags",
                                                   tag + "VERSION", tag + "FLAGS"):
            if name in ("", "(none)") or name.startswith("rpmlib("):
                continue  # Generated by RPM, not source dependencies.
            if spec_tag == "Provides" and name in (PACKAGE, f"{PACKAGE}(x86-64)"):
                continue  # RPM adds the new package's own EVR.
            op = op.strip()
            if op == "(none)":
                op = ""
            require(op in ("", "=", "<", ">", "<=", ">=", "==") and
                    (not op or version not in ("", "(none)")),
                    f"Unsupported dependency operator: {name!r} {op!r}")
            dep = spec_text(name)
            if op:
                dep += " " + op + " " + spec_text(version)
            qualifiers = [q for bit, q in SCRIPT_DEP_FLAGS.items()
                          if spec_tag == "Requires" and int(flags) & (1 << bit)]
            if qualifiers:
                for qualifier in qualifiers:
                    result.add(f"{spec_tag}({qualifier}): {dep}")
            else:
                result.add(f"{spec_tag}: {dep}")
    return sorted(result)


def scriptlets(rpm):
    for tag in ("TRIGGERSCRIPTS", "FILETRIGGERSCRIPTS", "TRANSFILETRIGGERSCRIPTS"):
        require(not rpm.array(tag), f"Upstream uses {tag}; review before repackaging.")
    result = {}
    for section, tag in SCRIPT_TAGS:
        body = rpm.tag(tag)
        if not body:
            continue
        prog = [row[0] for row in rpm.array(tag + "PROG")]
        if not prog:
            prog = ["/bin/sh"]
        require(len(prog) == 1 and prog[0] in ("/bin/sh", "/bin/bash", "/usr/bin/sh", "/usr/bin/bash"),
                f"Unsupported %{section} interpreter: {prog!r}")
        require(rpm.tag(tag + "FLAGS") in ("", "0"), f"Unsupported %{section} scriptlet flags.")
        require("\x00" not in body and not re.search(r"(?m)^\s*%(?:pre|post|files|description|changelog|prep|build|install)\b", body),
                f"Unsupported %{section} script text; inspect manually.")
        result[section] = (prog[0], body.rstrip("\n"))
    return result


def scriptlet_spec(scripts):
    # Percent signs are escaped so RPM does not expand shell printf formats as macros.
    return "\n\n".join(f"%{section} -p {prog}\n{body.replace('%', '%%')}"
                      for section, (prog, body) in scripts.items())


def file_metadata(rpm):
    rows = rpm.array("FILENAMES", "FILEMODES", "FILEUSERNAME",
                     "FILEGROUPNAME", "FILEFLAGS", "FILELINKTOS")
    require(rows, "RPM contains no file metadata.")
    caps = [row[0] for row in rpm.array("FILECAPS")]
    if not caps:
        caps = [""] * len(rows)
    require(len(caps) == len(rows), "RPM file capability array length mismatch.")
    result = {}
    for row, cap in zip(rows, caps):
        path, mode, user, group, flags, link = row
        p = PurePosixPath(path)
        require(p.is_absolute() and path == str(p) and ".." not in p.parts and
                (path == "/opt" or path == "/usr" or path == "/etc" or
                 path.startswith(("/opt/", "/usr/", "/etc/"))),
                f"Unexpected package path {path!r}; review upstream layout.")
        require(not any(c in path for c in ("*", "?", "[", "]", "{", "}", "\\", '"')),
                f"Path needs special manifest handling: {path!r}")
        spec_text(path)
        require(path not in result, f"Duplicate RPM path: {path!r}")
        require(user == "root" and group == "root",
                f"Non-root file ownership needs review: {path!r}")
        mode = int(mode)
        require(stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode),
                f"Unexpected file type: {path!r}")
        flags = int(flags)
        # Config/doc/missingok/noreplace/ghost/license/readme/artifact.
        supported = 1 | 2 | 8 | 16 | 64 | 128 | 256 | 4096
        require(not flags & ~supported, f"Unsupported RPM file flags on {path!r}: {flags}")
        cap = "" if cap in ("", "(none)", "=") else cap
        require(not cap or (stat.S_ISREG(mode) and re.fullmatch(r"[a-z0-9_,+= -]+", cap)),
                f"Unsupported file capabilities on {path!r}: {cap!r}")
        result[path] = (mode, user, group, flags, "" if link == "(none)" else link, cap)
    # A packaged symlink must not be an ancestor of another extracted path.
    links = {p for p, v in result.items() if stat.S_ISLNK(v[0])}
    for path in result:
        require(not any(str(parent) in links for parent in PurePosixPath(path).parents),
                f"Payload writes beneath a symlink: {path!r}")
    return result


def files_spec(files):
    manifest = []
    for path, (mode, user, group, flags, _, cap) in sorted(files.items()):
        attrs = [f"%attr({stat.S_IMODE(mode):04o},{user},{group})"]
        if stat.S_ISDIR(mode):
            attrs.append("%dir")
        if flags & 1:
            attrs.append("%config(noreplace)" if flags & 16 else "%config")
        elif flags & 16:
            raise RuntimeError(f"noreplace without config: {path}")
        for bit, directive in ((2, "%doc"), (8, "%missingok"), (64, "%ghost"),
                               (128, "%license"), (256, "%readme"), (4096, "%artifact")):
            if flags & bit:
                attrs.append(directive)
        if cap:
            attrs.append("%caps(" + cap + ")")
        attrs.append('"' + spec_text(path) + '"')
        manifest.append(" ".join(attrs))
    return "\n".join(manifest)


def render_spec(template, substitutions):
    # One regex pass: substitutions never cause another placeholder expansion.
    def replace(match):
        key = match.group(1)
        require(key in substitutions, "Unknown template placeholder: " + key)
        return substitutions[key]
    return re.sub(r"@([A-Z_0-9]+)@", replace, template)


def build_report(rpm_file, upstream, rebuilt=None):
    sections = [f"RPM: {rpm_file.name}", "Upstream dependencies and scriptlets:",
                run("rpm", "-qp", "--requires", rpm_file, capture=True),
                run("rpm", "-qp", "--scripts", rpm_file, capture=True),
                "Upstream file metadata:",
                run("rpm", "-qp", "--dump", rpm_file, capture=True),
                "File capabilities:",
                "\n".join(f"{p}: {v[-1]}" for p, v in file_metadata(upstream).items() if v[-1])]
    if rebuilt:
        sections.extend(["Local rebuilt RPM:", str(rebuilt.name),
                         run("rpm", "-qp", "--requires", rebuilt, capture=True),
                         run("rpm", "-qp", "--scripts", rebuilt, capture=True)])
    (DIST / "metadata.txt").write_text("\n".join(sections) + "\n")


def prepare_step():
    plan = json.loads((WORK / "plan.json").read_text())
    top = WORK / "rpmbuild"
    if top.exists():
        shutil.rmtree(top)
    for folder in ("BUILD", "BUILDROOT", "SOURCES", "SPECS", "RPMS", "SRPMS"):
        (top / folder).mkdir(parents=True)
    DIST.mkdir(exist_ok=True)
    rpm_file = top / "SOURCES" / plan["asset_name"]
    source_file = top / "SOURCES" / f"v{plan['version']}.tar.gz"
    download(plan["asset_url"], rpm_file, plan["sha256"], plan["asset_size"])
    source_sha = download(plan["source_url"], source_file)
    run("gzip", "-t", source_file)
    run("rpmkeys", "--checksig", "--nosignature", rpm_file)
    upstream = Rpm(rpm_file)
    require(upstream.tag("VERSION") == plan["version"] and upstream.tag("ARCH") == "x86_64",
            "Upstream RPM version or architecture does not match the Release.")
    require(upstream.tag("NAME") in ("clash-party", "mihomo-party"),
            "Unexpected upstream RPM package name.")
    require(upstream.tag("EPOCH") in ("", "0"), "Unexpected upstream RPM epoch.")
    prefixes = upstream.array("PREFIXES")
    if prefixes:
        print(f"Upstream RPM relocation prefixes: {prefixes}")
    declared_license = upstream.tag("LICENSE").strip()
    reviewed_license = os.environ.get("RPM_LICENSE", "").strip()
    print(f"Upstream RPM license: {declared_license!r}")
    if yes("PUBLISH"):
        require(
            reviewed_license.lower() not in (
                "", "unknown", "unlicensed", "none"
            ),
            "Configure RPM_LICENSE before publishing."
        )
    license_text = reviewed_license or declared_license or "Unknown"
    files = file_metadata(upstream)
    deps = dependencies(upstream)
    scripts = scriptlets(upstream)
    build_report(rpm_file, upstream)
    today = dt.datetime.now(dt.timezone.utc).strftime("%a %b %d %Y")
    spec = render_spec((ROOT / "clash-party.spec.in").read_text(), {
        "VERSION": plan["version"], "RELEASE": plan["release"], "LICENSE": spec_text(license_text),
        "ASSET_SHA256": plan["sha256"], "SOURCE_SHA256": source_sha,
        "DEPENDENCIES": "\n".join(deps), "SCRIPTLETS": scriptlet_spec(scripts),
        "FILES": files_spec(files),
        "CHANGELOG": f"* {today} Automated COPR Packager - {plan['version']}-{plan['release']}\n"
                     "- Repackage verified official upstream RPM.",
    })
    spec_file = top / "SPECS" / "clash-party.spec"
    spec_file.write_text(spec)
    (DIST / "clash-party.spec").write_text(spec)
    (DIST / "release.json").write_text(json.dumps({**plan, "source_sha256": source_sha}, indent=2) + "\n")
    run("rpmbuild", "-ba", "--define", f"_topdir {top}", spec_file)
    srpms = list((top / "SRPMS").glob("*.src.rpm"))
    binaries = list((top / "RPMS" / "x86_64").glob("clash-party-*.x86_64.rpm"))
    require(len(srpms) == len(binaries) == 1, "Expected one SRPM and one x86_64 RPM.")
    rebuilt = Rpm(binaries[0])
    require(file_metadata(rebuilt) == files, "Rebuilt RPM differs in file metadata.")
    require(scriptlets(rebuilt) == scripts, "Rebuilt RPM differs in install/erase scriptlets.")
    # Self-provides are regenerated; dependency ordering and actual requirements are checked.
    require(set(deps) <= set(dependencies(rebuilt)), "Rebuilt RPM lost upstream dependencies.")
    same_digest_algo = upstream.tag("FILEDIGESTALGO") == rebuilt.tag("FILEDIGESTALGO")
    if same_digest_algo:
        require(dict(upstream.array("FILENAMES", "FILEDIGESTS")) == dict(rebuilt.array("FILENAMES", "FILEDIGESTS")),
                "File content digests differ.")
    else:
        print("WARNING: Different file digest algorithms; byte comparison not performed.")
    build_report(rpm_file, upstream, binaries[0])
    with (DIST / "metadata.txt").open("a") as report:
        report.write("\nLocal RPM build and header comparison passed.\n")
    (WORK / "srpm-path.txt").write_text(str(srpms[0]))
    print(f"Local verification passed; SRPM ready: {srpms[0].name}")


def publish_step():
    require(yes("PUBLISH") and yes("PUBLISH_ENABLED"), "Publishing not enabled.")
    plan = json.loads((WORK / "plan.json").read_text())
    srpm = Path((WORK / "srpm-path.txt").read_text())
    require(srpm.is_file() and srpm.parent == WORK / "rpmbuild" / "SRPMS", "No verified SRPM.")
    client, owner, name, (build, reason) = check_copr(plan)
    if not build:
        print(reason)
        return
    # Recheck after local build to avoid submitting duplicates. No blind POST retries.
    client.build_proxy.check_before_build(
        owner,
        name,
        buildopts={"progress_callback": None},
    )
    submitted = client.build_proxy.create_from_file(owner, name, str(srpm))
    build_id = submitted.id
    print(f"COPR build: {COPR_URL}/coprs/{owner}/{name}/build/{build_id}/", flush=True)
    deadline = time.monotonic() + 45 * 60
    while time.monotonic() < deadline:
        current = client.build_proxy.get(build_id)
        print(f"Build {build_id}: {current.state}", flush=True)
        if current.state == "succeeded":
            return
        if current.state in TERMINAL:
            raise RuntimeError(f"COPR build {build_id} ended in state {current.state}.")
        time.sleep(30)
    raise RuntimeError(f"COPR build {build_id} is still running. Next scheduled job will check its state.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("plan", "prepare", "publish"))
    args = parser.parse_args()
    {"plan": plan_step, "prepare": prepare_step, "publish": publish_step}[args.command]()


if __name__ == "__main__":
    main()
