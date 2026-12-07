import fs from "node:fs/promises";
import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { FAIL_ANALYSIS_PROMPT, GET_IMPROVEMENT_PROMPT, GET_PROBLEM_PROMPT, GET_SOLUTION_PROMPT } from "./prompt/agent.js";
import { treeImplementationPrompt, treeOrchestrationPrompt } from "./prompt/tree.js";
const MAX_STEPS = 100;
const MAX_EVALUATIONS = 60;
const MAX_STALLED_STEPS = 10;
const runPython = promisify(execFile);
type Status = "active" | "paused" | "unexplored" | "completed" | "failed" | "pruned";
type Direction = "problem" | "principle" | "solution" | "algorithm";
type Outcome = "validated" | "algorithm_failure" | "implementation_failure" | "benchmark_failure" | "duplicate";
interface Pair {
  problem: string;
  improvement: string;
  reason: string;
}
interface Solution extends Pair {
  name: string;
  solution: string;
  expectedBenefit: string;
  tradeoffs: string;
}
interface Benchmark {
  scenario: string;
  metrics: Record<string, number | null>;
  request_counts: Record<string, number>;
}
interface Evaluation {
  outcome: Outcome;
  score: number | null;
  implementation: string | null;
  benchmark: Benchmark | null;
  detail: string;
}
interface State {
  direction: string;
  problems: string[];
  pairs: Pair[];
  solutions: Solution[];
  problem: string | null;
  principle: string | null;
  solution: Solution | null;
  base: Evaluation | null;
  best: Evaluation | null;
  current: Evaluation | null;
  last: Evaluation | null;
  evidence: string[];
}
interface Branch {
  id: string;
  parent: { id: string; version: number } | null;
  children: string[];
  status: Status;
  closedAt: number;
  versions: State[];
}
interface Decision {
  action: string;
  reason: string;
  instruction: string;
  targetNodeId?: string;
  version?: number;
  direction?: Direction;
  selection?: string;
  problem?: string;
  status?: Status;
  evidenceIds?: string[];
}
interface Finding {
  id: string;
  node: string;
  version: number;
  step: number;
  kind: string;
  text: string;
  sources: string[];
}
type Ask = (input: unknown, instructions: string) => Promise<string>;
const actionLabels: Record<string, string> = {
  A: "Identify problems", B: "Match improvement principles", C: "Propose solutions",
  D: "Implement and evaluate", E: "Analyze evaluation", F: "Confirm evaluation",
  G: "Finish search", H: "Create branch", I: "Switch branch", J: "Inspect branch",
  K: "Update branch status",
};
const logSummary = (value: string) => value.replace(/\s+/g, " ").trim().slice(0, 240);
const normalize = (value: string) => value.normalize("NFKC").toLowerCase().replace(/[\p{P}\s]+/gu, " ").trim();
const digest = (value: string) => createHash("sha256").update(value).digest("hex");
const latest = (node: Branch) => node.versions[node.versions.length - 1]!;
const parse = (value: string): unknown => JSON.parse(value.trim().replace(/^```(?:json)?\s*|\s*```$/gi, ""));
const objects = (value: unknown): Record<string, unknown>[] => {
  if (!Array.isArray(value)) throw new Error("Expected a JSON array");
  return value.filter(item => item && typeof item === "object" && !Array.isArray(item));
};
const message = (error: unknown) => error instanceof Error ? error.message : String(error);
function readDecision(value: unknown): Decision {
  if (!value || typeof value !== "object") throw new Error("Expected a decision object");
  const decision = value as Decision;
  if (!/^[A-K]$/.test(decision.action) || typeof decision.reason !== "string" ||
      typeof decision.instruction !== "string" || !decision.reason.trim() ||
      (decision.selection !== undefined && typeof decision.selection !== "string") ||
      (decision.problem !== undefined && typeof decision.problem !== "string") ||
      (decision.evidenceIds !== undefined &&
        (!Array.isArray(decision.evidenceIds) || decision.evidenceIds.some(id => typeof id !== "string")))) {
    throw new Error("Invalid orchestration decision");
  }
  return decision;
}
function readBenchmark(value: unknown): Benchmark {
  const result = value as Benchmark;
  if (!result || typeof result.scenario !== "string") throw new Error("Missing benchmark scenario");
  const counts = result.request_counts;
  const metrics = result.metrics;
  if (!counts || !metrics || !["total", "completed", "failed", "rejected", "dropped", "incomplete"]
    .every(key => Number.isSafeInteger(counts[key]) && counts[key]! >= 0)) {
    throw new Error("Invalid request counts");
  }
  const { total, completed, failed, rejected, dropped, incomplete } = counts;
  if (!total || completed! + failed! + rejected! + dropped! + incomplete! !== total ||
      typeof metrics.completion_rate !== "number" || !Number.isFinite(metrics.completion_rate) ||
      Math.abs(metrics.completion_rate - completed! / total) > 1e-6) {
    throw new Error("Inconsistent request counts or completion rate");
  }
  return result;
}
function score(result: Benchmark): number | null {
  const { metrics, request_counts: counts } = result;
  if (counts.failed! || counts.rejected! || counts.dropped! || metrics.completion_rate! < 0.999) return null;
  const dimensions = [
    ["average_response_time", 10, 0.49],
    ["p95_response_time", 20, 0.23],
    ["p99_response_time", 20, 0.23],
    ["algorithm_execution_time", 0.02, 0.05],
  ] as const;
  return 100 * dimensions.reduce((sum, [key, scale, weight]) => {
    const value = metrics[key];
    if (typeof value !== "number" || !Number.isFinite(value) || value < 0) {
      throw new Error(`Invalid benchmark metric: ${key}`);
    }
    return sum + weight / (1 + value / scale);
  }, 0);
}
// Replace only the class binding in the prepared benchmark. Every run uses the same
// simulator, scenario, request generator and metric calculations.
const benchmarkRunner = String.raw`
import ast
import json
import sys
import traceback
import types
from pathlib import Path
harness, *candidate = sys.argv[1:]
loading_candidate = False
try:
    tree = ast.parse(Path(harness).read_text(), filename=harness)
    namespace = {"__name__": "__main__", "__file__": harness}
    if candidate:
        classes = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "LoadBalancer"]
        if len(classes) != 1:
            raise ValueError("Expected exactly one top-level LoadBalancer class in the fixed harness")
        loading_candidate = True
        path = candidate[0]
        module = types.ModuleType("tree_candidate")
        module.__file__ = path
        sys.modules[module.__name__] = module
        exec(compile(Path(path).read_text(), path, "exec"), module.__dict__)
        replacement = module.LoadBalancer
        if not isinstance(replacement, type):
            raise TypeError("LoadBalancer must be a class")
        loading_candidate = False
        namespace["_tree_candidate_class"] = replacement
        tree.body[tree.body.index(classes[0])] = ast.copy_location(
            ast.parse("LoadBalancer = _tree_candidate_class").body[0], classes[0]
        )
    exec(compile(ast.fix_missing_locations(tree), harness, "exec"), namespace)
except Exception as error:
    in_candidate = candidate and (
        loading_candidate or any(frame.filename == candidate[0] for frame in traceback.extract_tb(error.__traceback__))
    )
    print(json.dumps({
        "tree_error": "implementation_failure" if in_candidate else "benchmark_failure",
        "detail": str(error),
    }))
`;
export async function exploreTree(technology: string, doi: string, ask: Ask): Promise<string> {
  const input = resolve("data", technology.replace(/\s+/g, "_"), doi.replace(/\//g, "_"));
  const [paper, principles, harness] = await Promise.all([
    fs.readFile(`${input}/abstract.json`, "utf8").then(JSON.parse),
    fs.readFile(resolve(input, "../improvement_candidates/principles_flat.json"), "utf8").then(JSON.parse),
    fs.readFile(`${input}/benchmark/benchmark_burst.py`, "utf8"),
  ]);
  const title = String(paper.title ?? doi);
  const abstract = paper.fulltextExcerpts?.join(" ") || paper.abstract;
  if (!abstract || !Array.isArray(principles) || !principles.length) throw new Error("Missing paper context or improvement principles");
  const out = await fs.mkdtemp(`${input}/tree-`);
  console.log(`[tree] Starting ${technology} | DOI ${doi}`);
  console.log(`[tree] Budget: ${MAX_STEPS} decisions, ${MAX_EVALUATIONS} evaluations (including baseline)`);
  console.log(`[tree] Output: ${out}`);
  const harnessPath = `${out}/benchmark_burst.py`;
  const runnerPath = `${out}/benchmark_runner.py`;
  await Promise.all([fs.writeFile(harnessPath, harness), fs.writeFile(runnerPath, benchmarkRunner)]);
  const save = (path: string, value: unknown) => fs.writeFile(`${out}/${path}`, JSON.stringify(value, null, 2));
  const nodes = new Map<string, Branch>();
  const findings: Finding[] = [];
  const events: { step: number; node: string; version: number; decision: Decision | null; result: string }[] = [];
  const evaluated: { node: string; step: number; result: Evaluation }[] = [];
  const attempts = new Map<string, { findingCount: number; outcome: string }>();
  const implementations = new Map<string, Evaluation>();
  const forks = new Set<string>();
  const visited = new Set(["n0"]);
  let baseline: Benchmark | null = null;
  let active: Branch = { id: "n0", parent: null, children: [], status: "active", closedAt: -1, versions: [] };
  let inspection: unknown = null;
  let termination = "step budget exhausted";
  let stalled = 0;
  let evaluations = 0;
  async function evaluate(node: Branch, step: number, implementation: string | null): Promise<Evaluation> {
    if (evaluations >= MAX_EVALUATIONS) throw new Error("Evaluation budget exhausted");
    evaluations++;
    const started = Date.now();
    const label = `[evaluation ${evaluations}/${MAX_EVALUATIONS} | ${node.id}]`;
    console.log(`${label} Running ${implementation ?? "baseline"}`);
    const result: Evaluation = { outcome: "benchmark_failure", score: null, implementation, benchmark: null, detail: "" };
    try {
      const { stdout } = await runPython("python3", [runnerPath, harnessPath, ...(implementation ? [resolve(out, implementation)] : [])], {
        cwd: out, timeout: 30_000, maxBuffer: 1024 * 1024,
      });
      const raw = JSON.parse(stdout);
      if (raw?.tree_error) {
        result.outcome = raw.tree_error === "implementation_failure" ? "implementation_failure" : "benchmark_failure";
        result.detail = String(raw.detail);
      } else {
        const benchmark = readBenchmark(raw);
        if (baseline && (benchmark.scenario !== baseline.scenario || benchmark.request_counts.total !== baseline.request_counts.total)) {
          throw new Error("Evaluation workload differs from the baseline");
        }
        result.benchmark = benchmark;
        result.score = score(benchmark);
        result.outcome = result.score === null ? "algorithm_failure" : "validated";
        result.detail = result.score === null ? "Completion or request failure threshold was not met" : "Fixed benchmark passed";
      }
    } catch (error) {
      result.detail = message(error).slice(0, 1500);
    }
    evaluated.push({ node: node.id, step, result });
    await save(`evaluation-${step}.json`, result);
    const counts = result.benchmark?.request_counts;
    const scoreText = result.score === null ? "" : ` | score ${result.score.toFixed(2)}`;
    const requests = counts ? ` | completed ${counts.completed}/${counts.total}` : "";
    console.log(`${label} ${result.outcome}${scoreText}${requests} | ${((Date.now() - started) / 1000).toFixed(2)}s`);
    if (result.outcome !== "validated") console.log(`${label} ${logSummary(result.detail)}`);
    return result;
  }
  const root = await evaluate(active, 0, null);
  baseline = root.benchmark;
  active.versions.push({
    direction: title, problems: [], pairs: [], solutions: [], problem: null, principle: null,
    solution: null, base: root, best: root.outcome === "validated" ? root : null, current: root, last: root, evidence: [],
  });
  nodes.set(active.id, active);
  function stateView(state: State, limit = 8) {
    return {
      direction: state.direction.slice(0, 400),
      problem: state.problem,
      principle: state.principle,
      solution: state.solution?.name,
      problems: state.problems.slice(-limit),
      pairs: state.pairs.slice(-limit).map(({ problem, improvement }) => ({ problem, improvement })),
      solutions: state.solutions.slice(-limit).map(({ name, solution }) => ({ name, mechanism: solution.slice(0, 400) })),
      baseScore: state.base?.score,
      bestScore: state.best?.score,
      current: { score: state.current?.score, metrics: state.current?.benchmark?.metrics },
      latest: { outcome: state.last?.outcome, detail: state.last?.detail.slice(0, 300), score: state.last?.score },
      evidence: state.evidence,
    };
  }
  function sourceFor(decision: Decision) {
    const node = nodes.get(decision.targetNodeId ?? "");
    if (!node) throw new Error("Unknown target node");
    const version = decision.version ?? node.versions.length - 1;
    const snapshot = Number.isInteger(version) && version >= 0 ? node.versions[version] : undefined;
    if (!snapshot) throw new Error("Unknown state version");
    return { node, version, snapshot };
  }
  function addFinding(step: number, kind: string, value: string, sources: string[]) {
    const text = value.trim().slice(0, 1000);
    if (!text || findings.some(f => f.node === active.id && f.kind === kind && normalize(f.text) === normalize(text))) return;
    findings.push({ id: `k${findings.length + 1}`, node: active.id,
      version: active.versions.length - 1, step, kind, text, sources });
  }
  async function checkpoint() {
    const groups = new Map<string | null, typeof evaluated>();
    for (const entry of evaluated) {
      const key = entry.result.implementation;
      groups.set(key, [...(groups.get(key) ?? []), entry]);
    }
    const ranked = [...groups.values()].filter(group => group.every(e => e.result.outcome === "validated"))
      .map(group => ({ ...group[0]!, result: { ...group[0]!.result,
        score: group.reduce((sum, e) => sum + e.result.score!, 0) / group.length }, runs: group.length }))
      .sort((a, b) => b.result.score! - a.result.score!);
    const best = ranked.filter((entry, index) => ranked.findIndex(candidate =>
      candidate.result.implementation === entry.result.implementation) === index).slice(0, 5);
    const snapshot = { schemaVersion: 1, technology, doi, harnessHash: digest(harness), activeNodeId: active.id,
      termination, evaluations, nodes: [...nodes.values()], events, findings, evaluated, best };
    await save("tree.tmp", snapshot);
    await fs.rename(`${out}/tree.tmp`, `${out}/tree.json`);
  }
  if (!baseline || root.outcome === "benchmark_failure" || root.outcome === "implementation_failure") {
    active.status = "failed";
    termination = "fixed baseline could not be validated";
    await checkpoint();
    console.log(`[tree] Stopped: ${termination}`);
    return out;
  }
  await checkpoint();
  for (let step = 1; step <= MAX_STEPS; step++) {
    const origin = active;
    const version = origin.versions.length - 1;
    const state = structuredClone(latest(origin));
    const before = JSON.stringify(state);
    let decision: Decision | null = null;
    let outcome = "";
    let progress = false;
    let attemptKey: string | undefined;
    let findingCount = findings.length;
    const firstFinding = findings.length;
    const firstEvaluation = evaluated.length;
    const prefix = `[step ${step}/${MAX_STEPS} | ${origin.id} v${version}]`;
    const started = Date.now();
    console.log(`\n${prefix} Selecting action | ${origin.status} | ${nodes.size} branches`);
    try {
      decision = readDecision(parse(await ask({
        title, doi, active: { id: origin.id, version, status: origin.status, state: stateView(state) },
        tree: [...nodes.values()].map(node => ({
          id: node.id, parent: node.parent, children: node.children, status: node.status,
          latestVersion: node.versions.length - 1, direction: latest(node).direction.slice(0, 140),
          score: latest(node).best?.score ?? null, baseScore: latest(node).base?.score,
          currentScore: latest(node).current?.score, outcome: latest(node).last?.outcome,
          evaluationCount: evaluated.filter(e => e.node === node.id).length,
          attemptedActions: events.filter(e => e.node === node.id).slice(-8).map(e => ({ action: e.decision?.action, result: e.result.slice(0, 160) })),
          problems: latest(node).problems.slice(-5),
          solutions: latest(node).solutions.slice(-5).map(s => s.name),
        })),
        inspection, knowledge: findings.slice(-16).map(finding => ({ ...finding, text: finding.text.slice(0, 320) })),
        recentActions: events.slice(-6).map(event => ({
          node: event.node, action: event.decision?.action, result: event.result.slice(0, 220),
        })),
        budget: { decisions: MAX_STEPS - step + 1, evaluations: MAX_EVALUATIONS - evaluations },
      }, treeOrchestrationPrompt(technology))));
      inspection = null;
      const { action, instruction, reason } = decision;
      const target = decision.targetNodeId ? ` → ${decision.targetNodeId}` : "";
      console.log(`${prefix} ${action} · ${actionLabels[action]}${target}`);
      console.log(`${prefix} Reason: ${logSummary(reason)}`);
      if (instruction.trim()) console.log(`${prefix} Instruction: ${logSummary(instruction)}`);
      const evidence = [...new Set(decision.evidenceIds ?? [])];
      const sources = evidence.map(id => {
        const finding = findings.find(entry => entry.id === id);
        if (!finding) throw new Error(`Unknown finding: ${id}`);
        return finding;
      });
      if (["A", "B", "C", "D", "E", "F"].includes(action) && origin.status !== "active") {
        throw new Error("Switch to or reopen an active branch before running this action");
      }
      if (action === "G") {
        termination = reason;
        if (origin.status === "active") {
          origin.status = "completed";
          origin.closedAt = step;
        }
        outcome = "Search finished";
      } else if (action === "I") {
        if (decision.version !== undefined) throw new Error("Switching uses the latest state; use H to fork an older version");
        const { node } = sourceFor(decision);
        const closed = ["completed", "failed", "pruned"].includes(node.status);
        if (node === origin && !closed) throw new Error("Branch is already active");
        if (closed && !sources.some(source => source.step > node.closedAt)) {
          throw new Error("Reopening requires a finding recorded after closure");
        }
        if (visited.has(node.id) && !closed) throw new Error("Branch already visited without intervening exploration progress");
        if (origin !== node && origin.status === "active") origin.status = "paused";
        active = node;
        node.status = "active";
        visited.add(node.id);
        outcome = `Switched to ${node.id} version ${node.versions.length - 1}`;
      } else if (action === "J") {
        const { node, version: requestedVersion, snapshot } = sourceFor(decision);
        inspection = { id: node.id, version: requestedVersion, state: stateView(snapshot, 30),
          findings: findings.filter(f => f.node === node.id && f.version <= requestedVersion).slice(-8),
          recentActions: events.filter(e => e.node === node.id && e.version <= requestedVersion).slice(-5)
            .map(e => ({ step: e.step, action: e.decision?.action, result: e.result.slice(0, 250) })),
        };
        outcome = `Inspected ${node.id} version ${requestedVersion}`;
      } else if (action === "K") {
        const { node } = sourceFor(decision);
        if (decision.version !== undefined || !["completed", "failed", "pruned"].includes(decision.status ?? "") ||
            !["active", "paused", "unexplored"].includes(node.status)) throw new Error("Invalid lifecycle transition");
        node.status = decision.status!;
        node.closedAt = step;
        outcome = `Marked ${node.id} ${node.status}`;
        progress = true;
      } else if (action === "H") {
        const { node, version: sourceVersion, snapshot } = sourceFor(decision);
        const selection = decision.selection?.trim();
        const direction = decision.direction;
        if (!selection || !direction || !["problem", "principle", "solution", "algorithm"].includes(direction)) {
          throw new Error("Expected a branch direction and selection");
        }
        const child = structuredClone(snapshot);
        child.direction = selection;
        child.evidence = [...new Set([...child.evidence, ...evidence])];
        child.base = child.current;
      child.best = null;
      child.last = null;
        child.problem = null;
        child.principle = null;
        child.solution = null;
        if (direction === "problem") {
          if (!child.problems.includes(selection)) throw new Error("Problem is absent from source state");
          child.problem = selection;
          child.pairs = child.pairs.filter(pair => pair.problem === selection);
          child.solutions = child.solutions.filter(solution => solution.problem === selection);
        } else if (direction === "principle") {
          const pairs = child.pairs.filter(pair => pair.improvement === selection && (!decision?.problem || pair.problem === decision.problem));
          if (pairs.length !== 1) throw new Error("Choose a unique problem/principle pair");
          child.problem = pairs[0]!.problem;
          child.principle = selection;
          child.pairs = pairs;
          child.solutions = child.solutions.filter(solution => solution.problem === child.problem && solution.improvement === selection);
        } else if (direction === "solution") {
          const matches = child.solutions.filter(solution => solution.name === selection);
          if (matches.length !== 1) throw new Error("Choose a unique solution from the source state");
          child.solution = matches[0]!;
          child.problem = child.solution.problem;
          child.principle = child.solution.improvement;
          child.solutions = matches;
          child.pairs = child.pairs.filter(pair => pair.problem === child.problem && pair.improvement === child.principle);
        } else {
          child.problems = [];
          child.pairs = [];
          child.solutions = [];
        }
        const key = JSON.stringify([node.id, sourceVersion, child.current?.implementation ?? null, direction, child.problem, child.principle, normalize(child.solution?.solution ?? child.direction)]);
        if (forks.has(key)) throw new Error("Direction already explored from this implementation; revisit its branch with I");
        forks.add(key);
        const branch: Branch = { id: `n${nodes.size}`, parent: { id: node.id, version: sourceVersion },
          children: [], status: "unexplored", closedAt: -1, versions: [child] };
        nodes.set(branch.id, branch);
        node.children.push(branch.id);
        if (origin.status === "active") origin.status = "paused";
        active = branch;
        active.status = "active";
        outcome = `Created ${branch.id} from ${node.id} version ${sourceVersion}`;
        progress = true;
      } else {
        const selection = decision.selection ?? state.solution?.name;
        const selected = state.solutions.find(solution => solution.name === selection);
        if (action === "B" && !state.problems.length) throw new Error("Identify problems before choosing principles");
        if (action === "C" && !state.pairs.length) throw new Error("Choose a problem/principle pair before generating solutions");
        if (action === "D" && !selected) throw new Error("Select an existing solution to implement");
        if (action === "E" && !state.last) throw new Error("No evaluation to analyze");
        if (action === "F" && (!state.current || state.current.outcome !== "validated" || !evidence.length)) {
          throw new Error("Confirmation requires a validated implementation and supporting findings");
        }
        const focus = [state.direction, state.problem, state.principle];
        const key = JSON.stringify([action, state.current?.implementation ?? null,
          action === "D" ? normalize(selected!.solution) : focus,
          action === "B" ? state.problems : action === "C" ? state.pairs.map(pair => [pair.problem, pair.improvement]) :
          action === "E" ? state.last : null]);
        const previous = attempts.get(key);
        findingCount = findings.length;
        // Generative actions may produce new artifacts even with identical inputs.
       // Only repeated non-generative analysis/confirmation requires new evidence.
       if (previous && ["E", "F"].includes(action) &&
           !sources.some(source => Number(source.id.slice(1)) > previous.findingCount)) {
         throw new Error("Repeated analysis or confirmation requires new findings");
       }
       attemptKey = key;
        state.evidence = [...new Set([...state.evidence, ...evidence])];
        const context = { title, doi, abstract, instruction, reason, direction: state.direction,
          branch: stateView(state), knowledge: findings.filter(f => evidence.includes(f.id)).concat(findings.slice(-8))
            .filter((finding, index, all) => all.findIndex(item => item.id === finding.id) === index) };
        if (action === "A") {
          const raw = parse(await ask(context, GET_PROBLEM_PROMPT(technology)));
          if (!Array.isArray(raw)) throw new Error("Expected a list of problems");
          const known = new Set(state.problems.map(normalize));
          for (const problem of raw) {
            if (typeof problem !== "string" || !normalize(problem) || known.has(normalize(problem))) continue;
            known.add(normalize(problem));
            state.problems.push(problem);
            addFinding(step, "problem", problem, evidence);
          }
          outcome = `Recorded ${state.problems.length} distinct problems`;
        } else if (action === "B" || action === "C") {
          const availableProblems = state.problem ? [state.problem] : state.problems;
          const availablePairs = state.pairs.filter(pair => availableProblems.includes(pair.problem) &&
            (!state.principle || state.principle === pair.improvement));
          const principleOptions = principles.map((p: { id: string; name: string; description: string }) =>
            `${p.id} : ${p.name} ${p.description}`);
          const raw = objects(parse(await ask({ ...context, problems: availableProblems,
            ...(action === "B" ? { principles: principleOptions } : { pairs: availablePairs }),
          }, action === "B" ? GET_IMPROVEMENT_PROMPT(technology) : GET_SOLUTION_PROMPT(technology))));
          for (const item of raw) {
            if (typeof item.problem !== "string" || typeof item.improvement !== "string" || !availableProblems.includes(item.problem)) continue;
            if (action === "B") {
              const principle = principleOptions.find((option: string, index: number) =>
                normalize(option) === normalize(item.improvement as string) ||
                normalize(principles[index].name) === normalize(item.improvement as string));
              if (!principle || (state.principle && principle !== state.principle) ||
                state.pairs.some(pair => pair.problem === item.problem && pair.improvement === principle)) continue;
              state.pairs.push({ problem: item.problem, improvement: principle, reason: String(item.reason ?? "") });
              addFinding(step, "principle", `${item.problem}: ${principle}`, evidence);
            } else if (availablePairs.some(pair => pair.problem === item.problem && pair.improvement === item.improvement) &&
              typeof item.name === "string" && item.name.trim() && typeof item.solution === "string" && item.solution.trim() &&
              !state.solutions.some(solution => normalize(solution.solution) === normalize(item.solution as string) ||
                normalize(solution.name) === normalize(item.name as string))) {
              const solution = { name: item.name, solution: item.solution, problem: item.problem, improvement: item.improvement,
                expectedBenefit: String(item.expectedBenefit ?? ""), tradeoffs: String(item.tradeoffs ?? ""), reason };
              state.solutions.push(solution);
              addFinding(step, "solution", `${solution.name}: ${solution.solution}`, evidence);
            }
          }
          outcome = action === "B" ? `Recorded ${state.pairs.length} distinct pairs` : `Recorded ${state.solutions.length} distinct solutions`;
        } else if (action === "E") {
          const implementation = state.last?.implementation;
          const analyses = objects(parse(await ask({ ...context, evaluation: state.last,
            implementation: implementation ? await fs.readFile(`${out}/${implementation}`, "utf8") : null,
          }, FAIL_ANALYSIS_PROMPT(technology))));
          for (const analysis of analyses) {
            if (typeof analysis.insight === "string" && analysis.insight.trim()) {
              addFinding(step, "analysis", JSON.stringify(analysis), evidence);
            }
          }
          outcome = "Analyzed latest evaluation";
        } else if (action === "F") {
          const confirmed = await evaluate(active, step, state.current!.implementation);
          state.last = confirmed;
          outcome = confirmed.outcome;
          addFinding(step, "confirmation", `${outcome}: ${confirmed.detail}; score ${confirmed.score}`, evidence);
        } else {
          if (evaluations >= MAX_EVALUATIONS) throw new Error("Evaluation budget exhausted");
          const code = (await ask({ ...context, solution: selected, harness,
            parentImplementation: state.current?.implementation ? await fs.readFile(`${out}/${state.current.implementation}`, "utf8") : null,
          }, treeImplementationPrompt)).trim().replace(/^```(?:python)?\s*|\s*```$/gi, "");
          const hash = digest(code.split(/\r?\n/).map(line => line.trimEnd()).filter(line => line.trim() && !line.trimStart().startsWith("#")).join("\n"));
          const duplicate = implementations.get(hash);
          state.solution = selected!;
          if (duplicate && duplicate.outcome !== "benchmark_failure" && duplicate.outcome !== "implementation_failure") {
            state.last = { ...duplicate, outcome: "duplicate", detail: `Implementation already evaluated: ${duplicate.implementation}` };
          } else if (!code || code === "null") {
            state.last = { outcome: "implementation_failure", score: null, implementation: null, benchmark: null, detail: "No Python implementation returned" };
          } else {
            const implementation = `candidate-${step}.py`;
            await fs.writeFile(`${out}/${implementation}`, code);
            state.last = await evaluate(active, step, implementation);
            implementations.set(hash, state.last);
            if (state.last.outcome === "validated") {
            state.current = state.last;
            if (state.best?.score == null || state.last.score! > state.best.score) state.best = state.last;
          }
          }
          outcome = state.last.outcome;
          addFinding(step, "evaluation", `${selected!.name}: ${outcome}; score ${state.last.score}; ${state.last.detail}`, evidence);
        }
        const prior = latest(origin);
       progress = state.problems.length > prior.problems.length ||
         state.pairs.length > prior.pairs.length || state.solutions.length > prior.solutions.length ||
         (action === "D" && state.last?.outcome === "validated" && state.last.implementation !== prior.last?.implementation) ||
         (action === "E" && findings.length > findingCount);
        if (before !== JSON.stringify(state)) {
          origin.versions.push(state);
          for (const finding of findings.slice(findingCount)) finding.version = origin.versions.length - 1;
        }
      }
    } catch (error) {
      outcome = `Rejected: ${message(error).slice(0, 1000)}`;
    }
    if (attemptKey) attempts.set(attemptKey, { findingCount, outcome });
    const event = { step, node: origin.id, version, decision, result: outcome };
    events.push(event);
    stalled = progress ? 0 : stalled + 1;
    if (progress) {
      visited.clear();
      visited.add(active.id);
    }
    const historyDir = `actions/${String(step).padStart(3, "0")}-${decision?.action ?? "invalid"}`;
    const activeVersion = active.versions.length - 1;
    await fs.mkdir(`${out}/${historyDir}`, { recursive: true });
    await save(`${historyDir}/history.json`, {
      ...event,
      actionLabel: decision ? actionLabels[decision.action] : null,
      originAfter: { id: origin.id, version: origin.versions.length - 1, status: origin.status },
      activeAfter: { id: active.id, version: activeVersion, status: active.status },
      progress,
      stalledSteps: stalled,
      elapsedMs: Date.now() - started,
      findings: findings.slice(firstFinding),
      evaluations: evaluated.slice(firstEvaluation),
    });
    console.log(`${prefix} ${logSummary(outcome)} | active ${active.id} v${activeVersion} | ${((Date.now() - started) / 1000).toFixed(2)}s`);
    console.log(`${prefix} History: ${historyDir}/history.json`);
    if (decision?.action === "G" && outcome === "Search finished") break;
    if (stalled >= MAX_STALLED_STEPS) {
      termination = "no meaningful progress";
      break;
    }
    await checkpoint();
  }
  await checkpoint();
  console.log(`\n[tree] Finished: ${logSummary(termination)} | ${nodes.size} branches, ${events.length} decisions, ${evaluations} evaluations`);
  return out;
}
const targetTechnology = "Round Robin, load balancing";
const doi = "10.48084_etasr.12773";
// 10.1109_smartcloud55982.2022.00044
// 10.1109_icaace61206.2024.10549453 !
// 10.12928_telkomnika.v16i3.5601
// 10.1088_1742-6596_2404_1_012047 x
// 10.1155_2016_3896065
// 10.3745_jips.2013.9.3.379 !
// 10.48084_etasr.12773 x
// 10.21742_apjcri.2016.09.01 !
// 10.5281_zenodo.15479273 x

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const { openAIClient } = await import("./llm/openai.js");
  const client = openAIClient.getClient();
  const output = await exploreTree(targetTechnology, process.argv[2] ?? doi, async (input, instructions) => {
    const result = await client.responses.create({
      model: "gpt-6.1-terra",
      input: JSON.stringify(input),
      instructions,
      max_output_tokens: 6_000,
    }, { timeout: 90_000, maxRetries: 0 });
    return result.output_text;
  });
  console.log(`Tree search results: ${output}`);
}
