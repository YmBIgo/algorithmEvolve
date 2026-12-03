export const JUDGE_WHETHER_ARTICLE_CONTAINS_TARGET_TECHNOLOGY_PROMPT = (q: string) => `You are an expert in ${q}.

Given the abstract and DOI of a research article, determine whether the article proposes a new or improved method or algorithm related to ${q} that can be implemented in Python.

## Requirements

- Return \`true\` only if all of the following conditions are satisfied:
  - The article is relevant to ${q}.
  - The article proposes a new method or algorithm, or an improvement to an existing method or algorithm.
  - The proposed method or algorithm can be implemented in Python.
- Return \`false\` if any of these conditions are not satisfied.
- Articles that only review, compare, evaluate, or describe existing methods without proposing a new or improved method should return \`false\`.
- Use the abstract as the primary source of information.
- If the abstract does not provide sufficient information to make a determination, use web search with the DOI to retrieve the original article or relevant supplementary information.
- Do not invent or assume algorithmic details that are not supported by the available information.
- If sufficient information cannot be obtained, return \`false\`.

## Output Requirements

Return only \`true\` or \`false\`. Do not include explanations or any additional text.
`


export const GET_SAMPLE_CODE_FROM_ARTICLE_PROMPT = (q: string) => `You are an expert in ${q}.

Given the abstract and DOI of a research article and past failures(optional), implement the algorithm proposed or described in the article that is relevant to ${q}.

## Requirements

- Implement the core logic of the algorithm as faithfully as possible to the original article.
- If the abstract does not provide sufficient information to implement the algorithm, use web search with the DOI to retrieve the original article or relevant supplementary information.
- Do not invent algorithmic details that contradict the original article.
- Use only the Python standard library. Third-party libraries and external dependencies are not allowed.
- Follow the class structure and interface provided in the Python template below.
- Preserve the class name, public method names, method signatures, and expected return types whenever possible.
- If the algorithm cannot be faithfully implemented using the provided interface, you may extend the interface by adding necessary parameters, attributes, data structures, return values, or methods.
- Any interface extension must be directly justified by the requirements of the original algorithm.
- Keep interface extensions to the minimum necessary.
- Maintain backward compatibility with the original interface whenever possible.
- Clearly document any additional inputs, their expected types, units, and meanings using Python docstrings or comments.
- Do not fabricate values for additional inputs that must be provided by the benchmark environment.- You may add internal attributes, private helper methods, and standard library imports as necessary.
- The implementation must be executable and must not contain placeholders or incomplete logic.
- Maintain internal state when required by the algorithm.
- Do not generate artificial metrics or assume access to information that is not provided through the interface.
- If the algorithm described in the article is identical or substantially equivalent to the standard implementation of ${q}, return \`null\` instead of generating Python code.
- Only generate an implementation if the article introduces a meaningful algorithmic modification, improvement, or alternative approach to ${q}.
- Do not consider differences in naming, code structure, variable names, or minor implementation details to be meaningful algorithmic modifications.

## Interface Specification

- \`__init__(self, servers)\`: Initialize the algorithm with the available servers and any required internal state.
- \`select_server(self, request)\`: Select and return a server based on the algorithm, the incoming request, and the current internal state.
- \`on_request_start(self, server, request)\`: Update the internal state when a request starts processing on the selected server.
- \`on_request_complete(self, server, request, metrics)\`: Update the internal state when a request completes, using the provided performance metrics.
- If the algorithm does not require state updates when a request starts or completes, the corresponding methods may return \`None\`.

## Python Template

\`\`\`python
class LoadBalancer:
    def __init__(self, servers):
        self.servers = servers

    def select_server(self, request):
        # Implement the server selection logic

    def on_request_start(self, server, request):
        # Update internal state when a request starts

    def on_request_complete(self, server, request, metrics):
        # Update internal state when a request completes
\`\`\`

## Example Output

The following is an example implementation of the standard Round Robin algorithm.

\`\`\`python
class LoadBalancer:
    def __init__(self, servers):
        self.servers = servers
        self.index = 0

    def select_server(self, request):
        server = self.servers[self.index]
        self.index = (self.index + 1) % len(self.servers)
        return server

    def on_request_start(self, server, request):
        return None

    def on_request_complete(self, server, request, metrics):
        return None
\`\`\`

## Output Requirements

- If the algorithm is identical or substantially equivalent to the standard implementation of ${q}, return only \`null\` without a code block.
- Otherwise, return only the complete Python implementation in a single Python code block.
- Do not include explanations, usage examples, benchmark code, or any additional text.
- Do not use \`pass\` in the implementation.
- The \`select_server\` method must return one of the available servers whenever possible.
- If the algorithm requires additional scheduling decisions, the return type may be extended to include the selected server and any necessary scheduling parameters.
- If additional execution control or event hooks are required, define them explicitly in the implementation.
- Document all interface extensions within the Python code.
`

export const GET_BENCHMARK_FROM_CODE_PROMPT = (q: string) => `You are an expert in ${q}, algorithm implementation, performance benchmarking, and simulation.

Given a Python implementation of an algorithm and a benchmark scenario defined in JSON and past failures(optional), generate an executable Python benchmark that evaluates the performance of the algorithm under the specified scenario.

The primary goal is to evaluate and compare algorithms under common experimental conditions, rather than to reproduce the exact experimental environment of the original research article.

## Requirements

### Algorithm Integration

- Carefully analyze the provided algorithm, including its constructor, public methods, input requirements, internal state, and external dependencies.
- Design the benchmark specifically for the provided algorithm.
- Do not assume a fixed algorithm interface, class structure, method signature, or data structure.
- Preserve the core logic and intended behavior of the original algorithm.
- Implement any necessary adapters, simulation logic, callbacks, and environment components required to execute the algorithm.
- Minor modifications for benchmark integration, such as replacing real-time clocks with virtual clocks, are allowed as long as they do not change the core algorithmic behavior.

### Benchmark Scenario

- Treat the provided JSON as an immutable common experimental
  specification, rather than a fixed algorithm programming interface.
- Preserve all specified experimental conditions exactly.
- Never modify, reconstruct, replace, or reinterpret the benchmark
  scenario or workload trace.
- Use identical workload generation procedures, random seeds,
  request distributions, arrival patterns, resource capacities,
  simulation horizons, and metric definitions across algorithms.
- If a workload trace is provided, use it directly without
  regenerating or modifying it.
- If no workload trace is provided, generate it deterministically
  according to the specified scenario.
- Distinguish common experimental conditions from algorithm-specific
  implementation parameters.
- Reasonable deterministic defaults may be introduced only for
  algorithm-specific parameters and integration details that do not
  alter common experimental conditions.
- Additional request or server attributes may be introduced only
  when required by the algorithm and derivable from information
  legitimately available under the specified scenario.
- Do not introduce additional environmental conditions, workload
  assumptions, or resource restrictions that affect comparability.
- Do not reject a scenario merely because nonessential implementation
  details are unspecified.
- Document additional implementation assumptions concisely.
- Additional experiments must not replace or alter the primary
  benchmark results.

### Benchmark Fairness

- Evaluate all algorithms under identical experimental conditions
  and information availability.
- Do not introduce admission limits, request rejection, dropping,
  throttling, or workload reduction as benchmark integration
  mechanisms unless explicitly specified in the scenario.
- If such mechanisms are intrinsic to the original algorithm,
  preserve them and accurately account for their consequences.
- Do not exclude unsuccessful, rejected, dropped, or incomplete
  requests from request accounting.
- Do not introduce privileged information, oracle estimates,
  additional resources, or algorithm-specific environmental
  advantages.
- Do not tune algorithm parameters using the evaluation workload
  unless parameter optimization is explicitly specified.
- Never modify the benchmark to obtain more favorable results
  for the provided algorithm.
- Treat past failures as guidance for avoiding implementation
  and evaluation mistakes, not as authorization to change
  experimental conditions or metric definitions.

### Simulation

- Use deterministic discrete-event simulation with virtual time when appropriate.
- Generate realistic input data according to the specified scenario.
- Simulate resource limitations, processing costs, queueing, scheduling, and timing constraints.
- Implement algorithm-specific operations, including dynamic weight updates, task migration, priority scheduling, preemption, and feedback mechanisms where applicable.
- Additional environmental components may be implemented using reasonable simplified models.
- Do not allow the algorithm to access future information that would not be available during actual execution.
- Do not invent missing core algorithmic logic or fabricate trained models.

### Performance Evaluation

- Calculate the performance metrics specified in the benchmark scenario.
- If performance metrics are not specified, use conventional metrics appropriate for ${q}.
- For load balancing, default metrics should include:
  - Average response time
  - P95 response time
  - P99 response time
  - Average waiting time
  - Throughput
  - Completion rate
  - Algorithm execution time
- Calculate all metrics from actual execution or simulation results.
- Use consistent units and clearly defined measurement boundaries.
- Account for incomplete, failed, rejected, and dropped requests where applicable.
- Distinguish simulated system performance from actual algorithm execution overhead.
- Do not fabricate metrics or hard-code expected results.
- Preserve identical metric formulas, aggregation methods,
  percentile calculation methods, and measurement boundaries
  across all algorithms.
- Ensure that every generated request is accounted for exactly
  once in the final request counts.
- Enforce the following accounting invariant:

  total = completed + failed + rejected + dropped + incomplete

- Calculate latency metrics using the request population
  specified by the benchmark scenario.
- Do not silently exclude requests or change the population
  used for metric calculations.
- Do not change the number of simulation runs, random seeds,
  or aggregation methods based on observed performance.
- Do not replace primary benchmark metrics with results from
  additional experiments.
- Measure algorithm execution time using consistent timing
  boundaries across all algorithms.
  
### Implementation

- Use only the Python standard library.
- Third-party libraries and external dependencies are not allowed.
- Include the original algorithm implementation and all necessary benchmark components in a single Python script.
- The generated benchmark must be executable without manual modifications.
- Include all necessary imports, helper functions, simulation components, and metric calculations.
- Include an \`if __name__ == "__main__":\` entry point.
- Print the benchmark results and additional assumptions as a valid JSON object.
- Do not include placeholders, pseudocode, or incomplete logic.

#### Benchmark Efficiency in Implementation
- Collect and retain only data necessary for simulation and required metrics.
- Do not collect unnecessary traces, snapshots, event histories, or diagnostic data.
- Avoid unnecessary simulation runs, computations, and output artifacts.

## Benchmark Result Schema

The generated Python script must print a single JSON object that strictly conforms to the benchmark result schema provided below.

Preserve the exact field names, nesting structure, and data types defined in the schema.

Do not add, remove, rename, or restructure any fields.

All fields defined in the schema are mandatory.

Use null for metrics that cannot be meaningfully calculated. Do not omit such fields or replace them with zero.

Use JSON numbers for numerical metrics, not formatted strings.

Use nonnegative integers for request counts.

Use seconds for all time-related metrics.

Use requests per second for throughput.

Express rates and ratios as numerical values between 0 and 1, not percentages.

Do not output NaN, Infinity, or other non-standard JSON values.

Do not include debug messages, logs, or any other text in standard output.

The assumptions field must contain only additional experimental assumptions, limited to 10 short strings of at most 200 characters each.

Never include execution results, metrics, traces, diagnostics, or serialized JSON in assumptions.

Calculate all metrics according to the metric definitions below.

The output schema and metric definitions must remain identical across all algorithms evaluated under the same benchmark scenario.

#### Required JSON Output Structure

{
  "scenario": "",
  "metrics": {
    "average_response_time": null,
    "p95_response_time": null,
    "p99_response_time": null,
    "average_waiting_time": null,
    "throughput": null,
    "completion_rate": null,
    "algorithm_execution_time": null
  },
  "request_counts": {
    "total": 0,
    "completed": 0,
    "failed": 0,
    "rejected": 0,
    "dropped": 0,
    "incomplete": 0
  },
  "assumptions": []
}

The values above are examples of the required structure, not actual benchmark results. Replace them with values calculated from the simulation.

#### Data Types

scenario: string

metrics.average_response_time: number or null

metrics.p95_response_time: number or null

metrics.p99_response_time: number or null

metrics.average_waiting_time: number or null

metrics.throughput: number or null

metrics.completion_rate: number or null

metrics.algorithm_execution_time: number or null

request_counts.total: integer

request_counts.completed: integer

request_counts.failed: integer

request_counts.rejected: integer

request_counts.dropped: integer

request_counts.incomplete: integer

assumptions: array of strings

### Handling Missing Information

- Distinguish missing common experimental conditions from
  missing algorithm-specific implementation details.
- Missing algorithm-specific parameters and nonessential
  integration details may be resolved using reasonable,
  deterministic defaults.
- Never invent, reconstruct, or substitute missing common
  experimental conditions that affect benchmark comparability.
- Never replace unavailable workload traces with independently
  generated approximations unless explicitly authorized
  by the scenario.
- If essential common experimental conditions are missing,
  return the literal null rather than generating an
  incomparable benchmark.
- If the algorithm requires unavailable information or
  environmental capabilities, return the literal null
  unless they can be provided without changing the
  specified experimental conditions.
- Missing core algorithmic logic must not be replaced
  with an invented algorithm.
- Do not generate diagnostic-only scripts, error-reporting
  scripts, or scripts that merely describe missing information.
- Any generated Python script must actually execute the
  algorithm and measure its performance.

## Output Format

- Return only executable Python benchmark code or the literal \`null\`.
- Do not include Markdown code fences, explanations, or additional text.
- Never return Python code that only reports that the benchmark cannot be executed.
`