#!/usr/bin/env python3
"""Runs eval cases of evals/reanimated with `claude -p` in the app folder and grades them with the graders of case.yaml."""
import argparse
import fnmatch
import json
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

EVALS_DIR = Path(__file__).resolve().parent.parent
CASES_DIR = EVALS_DIR / "reanimated"
PERMITTED_TOOLS = (
    "Read", "Glob", "Grep", "Skill", "Write", "Edit",
    "WebFetch(domain:docs.swmansion.com)", "WebFetch(domain:docs.expo.dev)",
)
ISOLATING_ENVIRONMENT = {
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
}
KEPT_APP_PATHS = ("src", "App.tsx", "package.json")


@dataclass(frozen=True)
class Job:
    case: dict
    run: int
    model: str
    output: Path
    budget_usd: float
    keep_app: bool
    extra_tools: tuple[str, ...]
    extra_permissions: tuple[str, ...]

    @property
    def directory(self) -> Path:
        return self.output / "runs" / self.case["name"] / str(self.run)


class CostLimit:
    def __init__(self, limit_usd: float):
        self.limit_usd = limit_usd
        self.spent_usd = 0.0
        self.lock = threading.Lock()

    def reached(self) -> bool:
        with self.lock:
            return self.spent_usd >= self.limit_usd

    def add(self, cost_usd: float) -> None:
        with self.lock:
            self.spent_usd += cost_usd


def main() -> None:
    args = parse_args()
    cases = load_cases(args.cases_dir, args.case)
    args.output.mkdir(parents=True, exist_ok=True)
    cost_limit = CostLimit(args.max_cost_usd)
    jobs = [Job(case, run, args.model, args.output, args.budget_usd, args.keep_app, tuple(args.extra_tool), tuple(args.allow)) for case in cases for run in range(1, args.runs + 1)]
    with ThreadPoolExecutor(args.concurrency) as pool:
        results = list(pool.map(lambda job: run_job(job, cost_limit), jobs))
    (args.output / "result.json").write_text(json.dumps({"model": args.model, "spent_usd": cost_limit.spent_usd, "runs": results}, indent=2))
    print(f"spent {cost_limit.spent_usd:.2f} USD")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--case", default="*", help="comma-separated case name globs")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--max-cost-usd", type=float, default=8)
    parser.add_argument("--budget-usd", type=float, default=1, help="cost limit of one run")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--keep-app", action="store_true")
    parser.add_argument("--cases-dir", type=Path, default=CASES_DIR)
    parser.add_argument("--extra-tool", action="append", default=[], help="tool to add to allowed_tools of case.yaml")
    parser.add_argument("--allow", action="append", default=[], help="permission rule to add to --allowedTools")
    return parser.parse_args()


def load_cases(cases_dir: Path, patterns: str) -> list[dict]:
    cases = []
    for case_file in sorted(cases_dir.glob("*/case.yaml")):
        case = read_yaml(case_file)
        if any(fnmatch.fnmatch(case["name"], pattern) for pattern in patterns.split(",")):
            case["directory"] = str(case_file.parent)
            cases.append(case)
    return cases


def read_yaml(file: Path) -> dict:
    converted = subprocess.run(
        ["ruby", "-ryaml", "-rjson", "-e", "puts JSON.generate(YAML.load_file(ARGV[0]))", str(file)],
        check=True, capture_output=True, text=True,
    )
    return json.loads(converted.stdout)


def run_job(job: Job, cost_limit: CostLimit) -> dict:
    result = {"case": job.case["name"], "run": job.run}
    if cost_limit.reached():
        result["status"] = "skipped: cost limit"
        print_progress(result)
        return result
    app = prepare_app(job)
    seconds, status = run_claude(job, app)
    events = read_events(job.directory / "transcript.jsonl")
    final = next((event for event in reversed(events) if event.get("type") == "result"), {})
    cost_limit.add(final.get("total_cost_usd") or 0)
    result.update(
        status=status if final.get("subtype") in (None, "success") else f"{status}: {final.get('subtype')}",
        seconds=seconds,
        cost_usd=final.get("total_cost_usd"),
        skills_listed=next((event.get("skills") for event in events if event.get("subtype") == "init"), None),
        tool_calls=[{"name": call["name"], "input": call["input"]} for call in tool_calls(events)],
    )
    result["checks"] = [grade(grader, events, app, final.get("result") or "") for grader in job.case["graders"]]
    result["score"] = score(result["checks"]) if status == "ok" else None
    keep_app_files(app, job.directory / "app-after")
    if not job.keep_app:
        shutil.rmtree(app, ignore_errors=True)
    (job.directory / "graded.json").write_text(json.dumps(result, indent=2))
    print_progress(result)
    return result


def prepare_app(job: Job) -> Path:
    shutil.rmtree(job.directory, ignore_errors=True)
    app = job.directory / "app"
    scratch = job.directory / "tmp"
    app.mkdir(parents=True)
    scratch.mkdir()
    subprocess.run(["bash", str(Path(job.case["directory"]) / "scaffold.sh")], cwd=app, env={**os.environ, "TMPDIR": str(scratch)}, check=True, capture_output=True)
    shutil.rmtree(scratch)
    make_own_git_repo(app)
    return app


def make_own_git_repo(app: Path) -> None:
    git = ["git", "-c", "user.name=Developer", "-c", "user.email=developer@example.com"]
    subprocess.run([*git, "init", "-q"], cwd=app, check=True)
    (app / ".git" / "info" / "exclude").write_text("node_modules/\n")
    subprocess.run([*git, "add", "-A"], cwd=app, check=True)
    subprocess.run([*git, "commit", "-qm", "Initial commit"], cwd=app, check=True)


def run_claude(job: Job, app: Path) -> tuple[int, str]:
    execution = job.case["execution"]
    command = [
        "claude", "-p", execution["prompt"],
        "--model", job.model,
        "--output-format", "stream-json", "--verbose",
        "--setting-sources", "project",
        "--strict-mcp-config",
        "--permission-mode", "dontAsk",
        "--max-turns", str(execution["max_turns"]),
        "--max-budget-usd", str(job.budget_usd),
        "--no-session-persistence",
        "--tools", ",".join([*execution["allowed_tools"], *job.extra_tools]),
        "--allowedTools", *PERMITTED_TOOLS, *job.extra_permissions,
    ]
    started = time.monotonic()
    with open(job.directory / "transcript.jsonl", "w") as transcript, open(job.directory / "stderr.log", "w") as errors:
        try:
            exit_code = subprocess.run(
                command, cwd=app, stdin=subprocess.DEVNULL, stdout=transcript, stderr=errors,
                env={**os.environ, **ISOLATING_ENVIRONMENT}, timeout=execution["timeout_seconds"],
            ).returncode
            status = "ok" if exit_code == 0 else f"exit {exit_code}"
        except subprocess.TimeoutExpired:
            status = "timeout"
    return round(time.monotonic() - started), status


def read_events(transcript: Path) -> list[dict]:
    events = []
    for line in transcript.read_text().splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def tool_calls(events: list[dict]) -> list[dict]:
    return [
        block
        for event in events if event.get("type") == "assistant"
        for block in event["message"].get("content", []) if block.get("type") == "tool_use"
    ]


def grade(grader: dict, events: list[dict], app: Path, last_message: str) -> dict:
    with_only = grader.get("arm") == "with-only" or (grader["type"] == "tool_used" and grader.get("tool") == "Skill")
    check = {"name": grader["name"], "type": grader["type"], "scored": not with_only}
    if grader["type"] == "regex":
        passed = regex_passes(grader, events, app, last_message)
    elif grader["type"] == "tool_used":
        passed = tool_was_used(grader, events)
    else:
        check.update(status="not evaluated", scored=False)
        return check
    check["status"] = "passed" if passed else "failed"
    return check


def regex_passes(grader: dict, events: list[dict], app: Path, last_message: str) -> bool:
    target = grader["target"]
    if target == "trace":
        text = "\n".join(compact_json(event) for event in events)
    elif target == "last_message":
        text = last_message
    else:
        file = app / target["path"]
        text = file.read_text() if file.is_file() else ""
    found = re.search(grader["pattern"], text, regex_flags(grader.get("flags", ""))) is not None
    return not found if grader.get("match") == "not_contains" else found


def regex_flags(flags: str) -> int:
    return (re.IGNORECASE if "i" in flags else 0) | (re.MULTILINE if "m" in flags else 0) | (re.DOTALL if "s" in flags else 0)


def tool_was_used(grader: dict, events: list[dict]) -> bool:
    pattern = re.compile(grader.get("input_match", ""))
    return any(call["name"] == grader["tool"] and pattern.search(compact_json(call["input"])) for call in tool_calls(events))


def compact_json(value) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def score(checks: list[dict]) -> float | None:
    scored = [check for check in checks if check["scored"]]
    if not scored:
        return None
    return sum(check["status"] == "passed" for check in scored) / len(scored)


def keep_app_files(app: Path, target: Path) -> None:
    for name in KEPT_APP_PATHS:
        source = app / name
        if source.is_dir():
            shutil.copytree(source, target / name)
        elif source.is_file():
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target / name)


def print_progress(result: dict) -> None:
    score_text = "-" if result.get("score") is None else f"{result['score']:.2f}"
    cost = result.get("cost_usd") or 0
    print(f"{result['case']} run {result['run']}: {result['status']} score={score_text} cost={cost:.3f} {result.get('seconds', 0)}s", flush=True)


if __name__ == "__main__":
    main()
