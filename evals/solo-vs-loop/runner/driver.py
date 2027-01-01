"""Runs one arm of one Click task inside the container and writes /work/result.json."""
import json, subprocess, sys, time
from pathlib import Path
W, WT, KIT = Path("/work"), Path("/work/wt"), Path("/kit/repo")
task, arm = json.loads((W / "task.json").read_text()), sys.argv[1]
GATE = "python -m pytest -q " + " ".join(task["suites"])
RULES = (f"You are in a checkout of the Click library at {WT}. Request:\n\n{task['request']}\n\nVisible test modules: "
         f"{', '.join(task['suites'])}. Run them with: {GATE}\nTest and self-review as you normally would. "
         "Do not look up upstream code, reference tests or other solutions.")
R = dict(case=task["case"], arm=arm)
save = lambda: (W / "result.json").write_text(json.dumps(R, indent=1))
def sh(cmd, **k): return subprocess.run(cmd, shell=isinstance(cmd, str), cwd=WT, text=True, capture_output=True, **k)
def git(*a): return subprocess.run(["git", *a], cwd=WT, text=True, capture_output=True, check=True).stdout.strip()
def codex(prompt, name, *extra, resume=None, timeout=900):
    cmd = ["codex", "exec", "-m", "gpt-6.3-astra", "-c", 'model_reasoning_effort="high"', "--dangerously-bypass-approvals-and-sandbox",
           "-o", str(W / f"{name}.md"), *extra, *(["resume", resume] if resume else []), "-"]
    before = set((W / "logs").glob("codex-*.jsonl")); t = time.monotonic()
    r = subprocess.run(cmd, cwd=WT, input=prompt, text=True, capture_output=True, timeout=timeout)
    if r.returncode: raise RuntimeError(f"{name}: {r.stderr[-1500:]}")
    log = (set((W / "logs").glob("codex-*.jsonl")) - before).pop()
    thread = next(json.loads(l)["thread_id"] for l in log.open() if '"thread.started"' in l)
    return (W / f"{name}.md").read_text(), thread, round(time.monotonic() - t, 1)
def snap(name):
    if git("status", "--porcelain"): git("add", "-A"); git("commit", "-qm", "Implement the request")
    d = lambda p: subprocess.run(["git", "diff", "--no-color", "main", "HEAD", "--", p], cwd=WT, text=True, capture_output=True, check=True).stdout
    n = [l.split("\t") for l in git("diff", "--numstat", "main", "HEAD", "--", "src").splitlines()]
    R[name] = dict(head=git("rev-parse", "HEAD"), patch=d("src"), tests=d("tests"), lines=sum(int(a) + int(b) for a, b, _ in n)); save()
try:
    if arm == "solo":
        _, _, R["build_s"] = codex(RULES + "\nLeave the finished change in the working tree.", "solo")
        snap("final")
    else:
        skill = (KIT / "plugins/engineering-workflows/skills/delivery-loop/SKILL.md").read_text()
        schema = W / "contract.schema.json"; s = {"type": "string"}; a = {"type": "array", "items": s}
        props = dict(outcomes=a, non_goals=a, owned_files=a, design_note=s)
        schema.write_text(json.dumps(dict(type="object", properties=props, required=list(props), additionalProperties=False)))
        text, thread, t1 = codex(f"{RULES}\n\nFollow this delivery-loop skill:\n\n{skill}\n\nDo only step 1 (Cut) now, read-only. This changes a public API, so it "
            "counts as risky and needs a design note. The approach check runs next, outside this session. Return the problem contract and design note.", "contract", "--output-schema", str(schema))
        c = R["contract"] = json.loads(text); done, goals = "\n".join(c["outcomes"]), "\n".join(c["non_goals"]); save()
        t = time.monotonic()
        ap = sh(["node", str(KIT / "scripts/codex-review.js"), "main", "--approach", "--done", f"{done}\n\nNon-goals:\n{goals}\n\nProposed design:\n{c['design_note']}"], timeout=720)
        while ap.returncode == 75: ap = sh(ap.args, timeout=720)
        R["approach_s"] = round(time.monotonic() - t, 1); R["approach_exit"] = ap.returncode; R["approach"] = (ap.stdout or ap.stderr)[-6000:]; save()
        _, _, t2 = codex(f"The approach check returned:\n{R['approach']}\n\nNow do step 2 (Build) and commit locally on this branch. "
            "Do not push, open a PR or start a review; those run next, outside this session.", "build", resume=thread)
        R["build_s"] = round(t1 + t2, 1); snap("draft")
        git("push", "-q", "origin", "work")
        (W / "body.md").write_text(f"## Why\n\n{task['request']}\n\n## Problem contract\n\n{done}\n\nNon-goals:\n{goals}\n")
        args = dict(wt=str(WT), base="main", pr="1", gate=GATE, done=done, nonGoals=goals, deep=True, rules="the repository's own conventions")
        (W / "converge-args.json").write_text(json.dumps(args)); t = time.monotonic()
        with (W / "logs/converge.err").open("w") as err:
            try:
                p = subprocess.run(["node", str(KIT / "scripts/converge-pr.js")], cwd=WT, input=json.dumps(args), text=True, stdout=subprocess.PIPE, stderr=err, timeout=1800)
                R["review_exit"] = p.returncode; R["review"] = json.loads(p.stdout) if p.stdout.strip() else None
            except subprocess.TimeoutExpired: R["review_exit"] = "timeout"
        R["review_s"] = round(time.monotonic() - t, 1)
        git("fetch", "-q", "origin", "work"); R["unpushed"] = git("rev-parse", "HEAD") != git("rev-parse", "FETCH_HEAD")
        git("reset", "-q", "--hard", "FETCH_HEAD"); git("clean", "-qfd"); snap("final") # unpushed leftovers are not the result
except Exception as e: R["error"] = f"{type(e).__name__}: {e}"[-3000:]
save()
