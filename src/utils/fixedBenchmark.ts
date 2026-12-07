// Replace only the class binding in the prepared benchmark. Every run uses the same
// simulator, scenario, request generator and metric calculations.
export const benchmarkRunner = String.raw`
import ast
import json
import sys
import traceback
import types
from pathlib import Path
embedded = globals().get("_fixed_sources")
if embedded:
    harness = __file__
    candidate = [harness + ":LoadBalancer"]
else:
    harness, *candidate = sys.argv[1:]
loading_candidate = False
try:
    tree = ast.parse(embedded[0] if embedded else Path(harness).read_text(), filename=harness)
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
        source = embedded[1] if embedded else Path(path).read_text()
        exec(compile(source, path, "exec"), module.__dict__)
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

// Embed the two sources so saved candidate benchmarks can be run independently.
export function standaloneBenchmark(harness: string, implementation: string): string {
  const sources = [harness, implementation].map(source =>
    source.split(/(?<=\n)/).map(line => `        ${JSON.stringify(line)}`).join("\n"));
  return `_fixed_sources = (\n    (\n${sources[0]}\n    ),\n    (\n${sources[1]}\n    ),\n)\n${benchmarkRunner}`;
}
