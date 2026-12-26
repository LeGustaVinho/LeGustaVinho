"""Generate the public profile cards with gh, git and scc 4.1.0."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html import escape
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import time
from xml.etree import ElementTree

OWNER = "LeGustaVinho"
EXCLUDED = {OWNER.casefold(), "voronoi"}  # Profile and repackaged SharpVoronoiLib
LOCAL = timezone(timedelta(hours=-3))
ASSETS = Path(__file__).resolve().parents[1] / "assets"
DAYS = 90
EXTENSIONS = "cs,rs,py,js,ts,tsx,jsx,kt,mjs,sql,css,scss,ps1,java,swift,cpp,h,hpp,sh,go,fs,bat,cmd,html,xaml"
EXCLUDE_DIRS = ".git,Plugins,Builds,fixtures,ModularGameUIKit,bindings,generated,vendor,docs,third_party"
SKIP_CHECKOUT = EXCLUDE_DIRS + ",node_modules,plugins,.obsidian,bin,obj,dist,.venv,site-packages,target"


def api(path):
    """Require all pages. A failed request must never publish partial totals."""
    for attempt in range(3):
        try:
            raw = subprocess.check_output(
                ["gh", "api", "--paginate", "--slurp", path], timeout=120
            )
            return [item for page in json.loads(raw) for item in page]
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            if attempt == 2:
                raise
            time.sleep(3 * (attempt + 1))


def measure(name, root):
    # Only read the default branch. Pin the history query to the scanned snapshot.
    repo = root / name
    subprocess.run([
        "git", "-c", "core.longpaths=true", "clone", "--quiet", "--depth=1",
        "--no-tags", "--single-branch", f"https://github.com/{OWNER}/{name}.git", repo
    ], check=True, timeout=180)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    records = api(f"repos/{OWNER}/{name}/commits?sha={sha}&author={OWNER}&per_page=100")
    commits = {
        row["sha"]: datetime.fromisoformat(row["commit"]["author"]["date"]).astimezone(LOCAL).date()
        for row in records
        if (row["author"] or {}).get("login", "").casefold() == OWNER.casefold()
    }
    print(f"{name} at {sha[:10]}: {len(commits)} attributed commits", flush=True)
    return commits


def private_history(repo, emails):
    # Deploy keys grant Git access only. Match the author's address against
    # digests verified against the owner's GitHub-attributed commits.
    log = subprocess.check_output(
        ["git", "log", "--format=%H%x00%at%x00%ae", "HEAD"],
        cwd=repo, stderr=subprocess.DEVNULL, timeout=120,
    )
    commits = {}
    for line in log.splitlines():
        oid, stamp, address = line.split(b"\0", 2)
        if hashlib.sha256(address.strip().lower()).hexdigest() in emails:
            commits[oid.decode("ascii")] = datetime.fromtimestamp(int(stamp), LOCAL).date()
    return commits


def checkout_source(repo, url, env):
    # Fetch history and trees, then only materialize source files at HEAD.
    # Skip large media, build outputs and vendored dependencies.
    patterns = [f"*.{ext}" for ext in EXTENSIONS.split(",")]
    # Exclude the files themselves. A directory-only rule still allows *.js
    # and the other extension patterns to bring bundled files back in.
    patterns.extend(f"!**/{folder}/**" for folder in SKIP_CHECKOUT.split(","))
    patterns.extend(["!*.generated.*", "!*_generated.rs", "!generated.rs"])
    options = dict(env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=True, timeout=420)
    subprocess.run(["git", "clone", "--quiet", "--filter=blob:none", "--no-checkout",
                    "--no-tags", "--single-branch", url, repo], **options)
    subprocess.run(["git", "sparse-checkout", "set", "--no-cone", "--stdin"],
                   input=("\n".join(patterns) + "\n").encode(), cwd=repo, **options)
    subprocess.run(["git", "checkout", "--quiet", "HEAD"], cwd=repo, **options)


def measure_private(config, root, commits):
    # Keep paths, identities and Git diagnostics out of public Actions logs.
    sources = config["sources"]
    emails = set(config["emails"])
    if not sources or not emails or len({s["name"] for s in sources}) != len(sources):
        raise ValueError("Invalid private configuration")
    with TemporaryDirectory() as tmp:
        hosts = Path(tmp) / "known_hosts"
        hosts.write_text("github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl\n")
        for i, source in enumerate(sources):
            name = source["name"]
            if not re.fullmatch(r"[\w.-]+", name, re.ASCII):
                raise ValueError("Invalid repository")
            key = Path(tmp) / "deploy"
            key.write_text(source["key"], encoding="ascii", newline="\n")
            key.chmod(0o600)
            env = os.environ.copy()
            env.pop("GH_TOKEN", None)
            env["GIT_SSH_COMMAND"] = (
                "ssh -F /dev/null -o BatchMode=yes -o IdentitiesOnly=yes "
                "-o StrictHostKeyChecking=yes -o HostKeyAlgorithms=ssh-ed25519 "
                f"-o UserKnownHostsFile={hosts} -i {key}"
            )
            repo = root / f"private-{i}"
            checkout_source(repo, f"git@github.com:{OWNER}/{name}.git", env)
            key.unlink()
            commits.update(private_history(repo, emails))
    return len(sources)


def languages(root):
    # One scan deduplicates files across projects. Include tests, skip fixtures,
    # generated bindings, bundled Unity packages and third-party JS libraries.
    output = subprocess.check_output([
        "scc", "-f", "json", "--no-min-gen", "--no-duplicates",
        "--generated-markers", "do not edit,<auto-generated />,@generated",
        "-i", EXTENSIONS,
        "--count-as", "ts:TypeScript",
        "--exclude-dir", EXCLUDE_DIRS,
        "-M", r"gradlew\.bat|cytoscape|cose-base\.js|layout-base\.js|Revisao-UI-UX|\.g\.cs$",
        root,
    ], timeout=180, stderr=subprocess.DEVNULL)
    return Counter({lang["Name"]: lang["Code"] for lang in json.loads(output) if lang["Code"]})


def render(projects, commits, counts, updated_at, mobile=False):
    width, height, pad = (350, 348, 18) if mobile else (880, 190, 26)
    today = updated_at.date()
    timestamp = f"Updated {updated_at:%b %d, %Y} · {updated_at:%H:%M} BRT"
    total = sum(counts.values())
    recent = [day for day in commits.values() if 0 <= (today - day).days < DAYS]
    stats = [
        (f"{total:,}", "Lines of code"),
        (f"{len(commits):,}", "Total commits"),
        (f"{len(recent) / DAYS:.2f}", "Commits per day"),
        (f"{len(set(recent))}/{DAYS}", "Days with commits"),
    ]
    summary = (
        f"{projects} public and private projects through {today}: {total:,} lines of code, "
        f"{len(commits):,} total commits. Last {DAYS} days: {len(recent):,} commits "
        f"on {len(set(recent))} distinct days, averaging {len(recent) / DAYS:.2f} per day. "
        f"{timestamp}."
    )
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" role="img" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="Segoe UI,Arial,sans-serif">',
        f'<title>{summary}</title>',
        '<defs><linearGradient id="night" x2="1" y2=".35"><stop stop-color="#11172b"/>'
        '<stop offset=".72" stop-color="#171a34"/><stop offset="1" stop-color="#211d3d"/>'
        '</linearGradient></defs>',
        f'<rect x=".5" y=".5" width="{width-1}" height="{height-1}" rx="10" '
        'fill="url(#night)" stroke="#353854"/>',
    ]

    def text(x, y, content, size, color, weight=400, spacing=0):
        svg.append(f'<text x="{x}" y="{y}" fill="{color}" font-size="{size}" '
                   f'font-weight="{weight}" letter-spacing="{spacing}">{content}</text>')

    groups = [
        (f"{projects} PROJECTS · PUBLIC + PRIVATE", "#ffb78e", "M5 4 1 8l4 4m6-8 4 4-4 4m-2-10L7 14"),
        (f"LAST {DAYS} DAYS", "#c7abff", "M1 8h3l2-6 4 12 2-6h3"),
    ]
    for index, (label, color, icon) in enumerate(groups):
        x, y = (pad, 26 + index * 104) if mobile else (pad + index * 434, 29)
        svg.append(f'<path transform="translate({x} {y-13})" stroke="{color}" stroke-width="1.7" '
                   f'fill="none" stroke-linecap="round" stroke-linejoin="round" d="{icon}"/>')
        text(x + 24, y, label, 12, color, 700, 1.4)
        for column in range(2):
            value, caption = stats[2 * index + column]
            left = x + column * (162 if mobile else 212)
            text(left, y + (36 if mobile else 41), value, 28 if mobile else 34, "#fff8f2", 650, -0.9)
            text(left, y + (56 if mobile else 64), caption, 13 if mobile else 15, "#c6cde0")

    divider = "M18 104H332" if mobile else "M431 23V96"
    svg.append(f'<path d="{divider}" stroke="#383954"/>')
    top = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[:4]
    other = total - sum(lines for _, lines in top)
    if other:
        top.append(("Other", other))
    colors = ["#ffac80", "#79b9ff", "#bb9aff", "#ffda78", "#7e8aa7"]
    bar_x = pad
    for i, (language, lines) in enumerate(top):
        fraction = lines / total
        bar_width = (width - 2 * pad - 2 * (len(top) - 1)) * fraction
        svg.append(f'<rect x="{bar_x:.2f}" y="{213 if mobile else 118}" rx="2" '
                   f'width="{bar_width:.2f}" height="8" fill="{colors[i]}"/>')
        bar_x += bar_width + 2
        x, y = (pad + i % 2 * 162, 248 + i // 2 * 26) if mobile else ([26, 187, 395, 552, 737][i], 154)
        svg.append(f'<circle cx="{x+5}" cy="{y-5}" r="4.5" fill="{colors[i]}"/>')
        legend = f'{escape(language)}<tspan dx="6" fill="#b7c1da">{fraction:.1%}</tspan>'
        text(x + 17, y, legend, 13 if mobile else 15, "#f1f4ff", 500)
    if mobile:
        text(pad, 329, "Lines by language", 11, "#939cb9")
    svg.append(f'<text x="{width - pad}" y="{329 if mobile else 177}" text-anchor="end" '
               f'font-size="{11 if mobile else 10.5}" fill="#939cb9">{timestamp}</text>')
    svg.append("</svg>")
    document = "\n".join(svg) + "\n"
    ElementTree.fromstring(document)
    return document


def main():
    private_config = os.environ.pop("PROFILE_PRIVATE_SOURCES", "")
    names = sorted(
        repo["name"] for repo in api(f"users/{OWNER}/repos?type=owner&per_page=100")
        if repo["visibility"] == "public" and not repo["fork"] and repo["size"]
        and repo["name"].casefold() not in EXCLUDED
    )
    commits = {}
    with TemporaryDirectory() as base:
        root = Path(base) / "repos"
        root.mkdir()
        with ThreadPoolExecutor(max_workers=4) as pool:
            for history in pool.map(lambda name: measure(name, root), names):
                commits.update(history)
        try:
            private_count = measure_private(json.loads(private_config), root, commits)
            counts = languages(root)
        except Exception:
            raise SystemExit("Could not complete the private scan. Previous cards retained.") from None
    if not commits or not counts:
        raise RuntimeError("Empty activity data. Keeping the previous cards.")
    updated_at = datetime.now(LOCAL)
    for mobile in (False, True):
        document = render(len(names) + private_count, commits, counts, updated_at, mobile)
        path = ASSETS / ("activity-mobile.svg" if mobile else "activity.svg")
        path.write_text(document, encoding="utf-8", newline="\n")
    print(ElementTree.fromstring(document)[0].text)


if __name__ == "__main__":
    main()
