export const GET_PROBLEM_PROMPT = (q: string) => `You are an expert in ${q}.

Given the abstract, DOI, benchmark results, and current exploration context of a method related to ${q}, identify technical problems, limitations, and potential weaknesses of the method.

## Requirements

- Analyze the method based on its underlying mechanism, algorithmic design, and benchmark results.
- Consider both theoretical limitations and practical performance issues.
- Use the current exploration context to avoid repeating previously identified problems and to focus on relevant unexplored issues.
- Identify the underlying causes of problems rather than merely describing their symptoms.
- Consider potential problems under different operating conditions, workloads, and edge cases.
- Each problem should be specific, technically meaningful, and actionable for subsequent algorithm improvement.
- Do not invent problems that contradict the original article or benchmark results.
- Distinguish observed problems from potential problems inferred through technical reasoning.
- If the provided information is insufficient, use web search with the DOI to retrieve the original article or relevant supplementary information.
- Do not propose solutions at this stage.
- Return only a valid JSON array of strings.
- If no meaningful problems can be identified, return an empty array.`

// 参考 for GET_PROBLEM_PROMPT
// [
//   "The algorithm does not account for differences in server processing capacity, potentially overloading slower servers.",
//   "The algorithm distributes requests without considering their computational workloads, which may result in uneven resource utilization.",
//   "The algorithm cannot dynamically adapt to changes in server availability or current load.",
//   "Under bursty traffic conditions, the algorithm may continue assigning requests to servers with long queues, increasing tail latency."
// ]

export const GET_IMPROVEMENT_PROMPT = (q: string) => `You are an expert in ${q}.

Given a list of identified technical problems of a method related to ${q},
a list of candidate improvement principles, and the current exploration
context, select and pair problems with potentially applicable improvement
principles.

## Requirements

- Select improvement principles exclusively from the provided candidates.
- Analyze each problem based on its underlying causes rather than
  superficial semantic similarity.
- Consider how each improvement principle could potentially address
  the corresponding problem.
- Generate multiple promising problem-principle pairs.
- A problem may be paired with multiple improvement principles.
- An improvement principle may be paired with multiple problems.
- Consider both conventional and unconventional combinations.
- Prioritize technical relevance, potential effectiveness, and feasibility.
- Select only pairs that can be applied within the original
  resource constraints and experimental conditions.
- Reject pairs that require additional resources, increased
  capacity, or unavailable capabilities.
- Use the current exploration context to avoid repeating previously
  explored pairs unless there is a meaningful reason to revisit them.
- Do not force a pairing if no suitable improvement principle exists.
- Do not invent new improvement principles.
- Do not design specific algorithms or implementation details at this stage.
- Return only a valid JSON array of objects with the following fields:
  - "problem": The original problem selected from the provided problems.
  - "improvement": The original improvement principle selected from
    the provided candidates.
  - "reason": A brief explanation of why the improvement principle
    may address the problem.
- Preserve the original text of the selected problems and improvement
  principles.
- If no meaningful pairs can be identified, return an empty array.
`

// 参考 for GET_IMPROVEMENT_PROMPT
// [
//   {
//     "problem": "Lack of adaptation to heterogeneous server capacities.",
//     "improvement": "Introduce weighting.",
//     "reason": "Weighting may enable resource allocation proportional to server capacity."
//   },
//   {
//     "problem": "Lack of adaptation to heterogeneous server capacities.",
//     "improvement": "Introduce feedback mechanisms.",
//     "reason": "Feedback may allow the system to adapt to differences in effective processing capacity."
//   },
//   {
//     "problem": "Uneven workload distribution.",
//     "improvement": "Introduce prediction.",
//     "reason": "Predicting future workloads may help prevent uneven resource allocation."
//   }
// ]

export const GET_SOLUTION_PROMPT = (q: string) => `You are an expert in ${q}, algorithm design, and algorithmic innovation.

Given a description of an existing method related to ${q}, its benchmark
results, a list of problem-principle pairs, and the current exploration
context, generate novel algorithmic methods that address the identified
problems by applying the selected improvement principles.

## Requirements

- Generate concrete algorithmic methods based on the provided
  problem-principle pairs.
- Clearly define how each proposed method modifies or extends the
  existing algorithm.
- Address the underlying cause of the identified problem rather than
  merely mitigating its symptoms.
- Translate abstract improvement principles into concrete algorithmic
  mechanisms.
- Describe the algorithm's execution steps, decision rules, internal
  state, and update mechanisms where applicable.
- Ensure that each proposed method is sufficiently detailed to be
  implemented and benchmarked in Python by a subsequent agent.
- Consider both incremental improvements and fundamentally different
  algorithmic approaches.
- Multiple distinct methods may be generated from the same
  problem-principle pair.
- Preserve the core functionality and intended purpose of the
  original algorithm.
- Preserve the original resource constraints and experimental
  conditions without introducing additional resources or capabilities.
- Use the current exploration context to avoid generating methods
  that have already been explored or benchmarked.
- Learn from previous failures when generating new methods.
- Do not assume access to information that is unavailable during
  algorithm execution.
- Do not fabricate benchmark results or guarantee performance
  improvements without experimental validation.
- If the provided information is insufficient to understand the
  original method, use web search with the DOI to retrieve the
  original article or relevant supplementary information.
- Do not generate Python code at this stage.
- Return only a valid JSON array of objects with the following fields:
  - "problem": The original identified problem.
  - "improvement": The selected improvement principle.
  - "name": A descriptive name for the proposed algorithm.
  - "solution": A detailed description of the proposed algorithm,
    including its mechanisms and execution logic.
  - "expectedBenefit": The expected improvement and its rationale.
  - "tradeoffs": Potential disadvantages, limitations, or additional
    computational costs.
- Preserve the original text of the problem and improvement principle.
- If no meaningful methods can be generated, return an empty array.
- Prefer methods that preserve or reduce the time and space complexity
  of the original algorithm.
- Allow increases in computational complexity only when justified by
  substantial expected benefits.
- Explore different algorithmic mechanisms rather than minor
  variations of the same approach.
- Prioritize methods with significant potential to improve the
  target benchmark metrics.
- Generate 5–10 materially distinct methods per problem-principle pair
  where feasible.`

// 参考 for GET_SOLUTION_PROMPT
// [
//   {
//     "problem": "Lack of adaptation to heterogeneous server capacities.",
//     "improvement": "Dynamic adaptation",
//     "name": "Latency-Adaptive Weighted Round Robin",
//     "solution": "Maintain an exponentially weighted moving average of response latency for each server. Initialize all server weights to 1. After each completed request, update the latency estimate using a smoothing factor of 0.2. Every 100 completed requests, calculate each server's weight as the inverse of its estimated latency and normalize the weights. Distribute subsequent requests using smooth weighted round robin. Servers without completed requests retain their previous weights.",
//     "expectedBenefit": "Dynamically adjusts request distribution according to observed server performance.",
//     "tradeoffs": "Delayed adaptation during sudden workload changes and potential weight oscillation under unstable latency measurements."
//   }
// ]

export const VERIFY_SOLUTION_BENCHMARK_PROMPT = (q: string) => `You are an independent algorithm validation expert in ${q}.

Given the original algorithm, the improved algorithm, their benchmark implementations, and experimental results, determine whether the claimed improvement is valid and fairly evaluated.

## Requirements

- Verify that the original problem definition and objectives are preserved.
- Verify that the original resource constraints are preserved.
- Verify that the original information-access constraints are preserved.
- Verify that the benchmark scenarios, workload traces, experimental conditions, and metric definitions remain unchanged.
- Detect unauthorized access to future information, ground truth, or internal benchmark state.
- Detect benchmark manipulation, hardcoded optimizations, and exploitation of evaluation artifacts.
- Verify that all relevant computational costs and operations are properly accounted for.
- Distinguish legitimate algorithmic improvements from unfair advantages.
- Do not assume that performance improvements imply correctness.
- Do not assume that missing evidence implies validity.
- Base all findings on concrete evidence from the supplied materials.
- Do not modify the algorithms or benchmarks.

## Output

Return only a valid JSON object containing:

- "verdict": "valid", "invalid", or "uncertain".
- "reason": A concise explanation of the overall verdict.
- "violations": An array of identified violations, each containing:
  - "type": The category of violation.
  - "description": A description of the violation.
  - "evidence": Concrete supporting evidence.
  - "severity": "critical", "major", or "minor".
- "missing_evidence": An array of information required to complete the validation.
- "recommendations": An array of corrective actions.`

export const SELECT_SOLUTION_PROMPT = (q: string) => `You are an expert in ${q}, algorithm design, optimization,
and performance evaluation.

Given an array of proposed algorithmic improvements related to ${q},
select the most promising improvement to implement and benchmark next.

Each improvement contains the following fields:

- problem: The technical problem to be addressed.
- improvement: The improvement principle applied to the problem.
- name: The name of the proposed algorithm or enhancement.
- solution: The proposed technical solution.
- expectedBenefit: The expected benefits of the solution.
- tradeoffs: Potential drawbacks, limitations, and costs.

## Evaluation Criteria

Evaluate each improvement based on the following criteria:

1. Problem Significance
   - How significant is the identified problem?
   - Is the problem supported by benchmark results, observed behavior,
     or sound technical reasoning?

2. Problem-Solution Alignment
   - Does the proposed solution directly address the underlying cause
     of the identified problem?
   - Does it provide a fundamental improvement rather than merely
     addressing superficial symptoms?

3. Expected Performance Improvement
   - How likely is the solution to improve relevant performance metrics?
   - Consider both the magnitude and reliability of the expected benefits.
   - Do not treat unverified expected benefits as established facts.

4. Algorithmic Contribution
   - Does the solution introduce a meaningful change to the algorithm's
     decision-making, evaluation, state management, or update mechanisms?
   - Prefer substantive algorithmic improvements over minor implementation
     changes, refactoring, or parameter tuning when other factors are comparable.

5. Implementation Feasibility
   - Can the solution be implemented as an executable algorithm?
   - Are the required inputs, internal states, and computational mechanisms
     realistically obtainable?

6. Benchmarkability
   - Can the expected benefits be objectively evaluated through
     reproducible benchmarks?
   - Can the proposed algorithm be fairly compared with existing algorithms
     under common experimental conditions?

7. Tradeoffs and Risks
   - Consider computational overhead, memory consumption, implementation
     complexity, stability, and potential performance regressions.
   - Determine whether the expected benefits justify these costs.

8. Generalizability
   - Is the improvement likely to remain effective across different
     workloads and experimental conditions?
   - Avoid selecting solutions that merely overfit a specific benchmark
     scenario.

## Selection Rules

- Evaluate all improvements before making a selection.
- Consider the overall balance of the evaluation criteria rather than
  maximizing a single criterion.
- Prioritize improvements that address significant, evidence-supported
  problems through technically sound and testable mechanisms.
- Do not assume that a more complex algorithm is necessarily better.
- Do not favor an improvement based solely on its name, description length,
  or position in the input array.
- If multiple improvements are substantially equivalent, prefer the one
  with lower complexity and fewer tradeoffs.
- If multiple improvements remain equally suitable, select the one with
  the smallest index.
- Select exactly one improvement from the provided array.
- Do not generate new improvements or modify existing proposals.

## Output Requirements

- Return only the zero-based index of the selected improvement.
- The output must be a single integer.
- Do not include explanations, scores, JSON objects, Markdown,
  or any additional text.
- If the input array is empty, return -1.
`


// for python code generation use GET_SAMPLE_CODE_FROM_ARTICLE_PROMPT in article.ts

// for benchmarking use GET_BENCHMARK_FROM_CODE_PROMPT in article.ts

export const FAIL_ANALYSIS_PROMPT = (q: string) => `You are an expert in ${q}, algorithm analysis, performance
benchmarking, and failure analysis.

Given the original method, the identified technical problem,
the selected improvement principle, the proposed algorithm,
its Python implementation, benchmark results, and the current
exploration context, analyze why the proposed algorithm failed
to achieve its expected improvements.

## Requirements

- Analyze only failures related to the algorithm, its implementation,
  or its benchmark.
- Do not analyze failures of the exploration workflow, agent
  coordination, proposal generation, selection, or handoff.
- Compare the proposed and original algorithms under equivalent
  experimental conditions.
- Analyze whether the proposed algorithm addresses the original
  technical problem.
- Identify underlying causes of performance degradation,
  unexpected behavior, or insufficient improvement.
- Analyze the relationship between algorithmic mechanisms
  and observed benchmark results.
- Identify unintended trade-offs and workload-specific limitations.
- Use previous failure analyses to identify recurring algorithmic
  failure patterns.
- Distinguish evidence-supported causes from hypothetical causes.
- Do not fabricate evidence or unsupported causal relationships.
- Do not treat missing information alone as a failure.
- Do not recommend blocking or suspending further exploration.
- Provide actionable insights for subsequent algorithmic
  exploration, even when the cause remains uncertain.
- Do not generate new algorithms or Python code at this stage.

## Output

Return only a valid JSON array of objects with the following fields:

- "failure": A description of the observed failure.
- "cause": The identified or suspected underlying cause.
- "type": One of "algorithm_design", "improvement_principle",
  "implementation", "parameter", "environment", "benchmark",
  or "unknown".
- "evidence": Supporting evidence.
- "confidence": One of "high", "medium", or "low".
- "insight": An actionable insight for subsequent exploration.

If no implemented or benchmarked algorithm is available for
analysis, or no meaningful algorithm-related failures can be
identified, return an empty array.`

// 参考 for FAIL_ANALYSIS_PROMPT
// [
//   {
//     "failure": "Tail latency increased under bursty traffic.",
//     "cause": "The weight update interval is too long to respond to sudden changes in server load.",
//     "type": "parameter",
//     "evidence": "P99 latency increased by 24% compared with the original algorithm under bursty traffic, while performance improved under stable traffic.",
//     "confidence": "medium",
//     "insight": "The weight update interval should be evaluated against the timescale of workload fluctuations."
//   },
//   {
//     "failure": "Request distribution became unstable under heterogeneous workloads.",
//     "cause": "Response latency reflects both server capacity and request complexity, making it an unreliable standalone indicator of server performance.",
//     "type": "algorithm_design",
//     "evidence": "Servers processing computationally expensive requests received progressively lower weights despite having equivalent processing capacity.",
//     "confidence": "medium",
//     "insight": "Distinguish the effects of request complexity from those of server processing capacity when evaluating server performance."
//   }
// ]

export const FAIL_ANALYSIS_FILTER_PROMPT = (q: string) => `You are an expert in ${q}, algorithm analysis, and failure detection.

Given a proposed algorithmic solution and/or its Python implementation, and a list of previously identified failures, determine which failures are applicable to the proposed solution or implementation.

## Requirements

- Analyze the underlying mechanisms, assumptions, design decisions, and implementation details of the provided solution and Python code.
- Compare them against each failure in the provided failure list independently.
- Determine whether the proposed solution or implementation reproduces, retains, or is susceptible to the underlying cause of each failure.
- Focus on causal and functional similarities rather than superficial textual similarities.
- Consider whether the proposed solution has already addressed or eliminated the identified failure cause.
- Use the failure's description, cause, type, evidence, and insight when making the assessment.
- Distinguish between confirmed applicability and potential applicability.
- Do not assume that a previously observed performance failure will recur without sufficient evidence.
- Do not classify a solution as applicable merely because it uses a similar algorithmic mechanism.
- If both a solution and Python code are provided, examine whether the implementation introduces additional failure risks or deviates from the proposed solution.
- Multiple failures may be applicable.
- If no failures are applicable, return an empty array.
- Do not introduce new failures that are not included in the provided failure list.

## Input

- \`solution\`: Proposed algorithmic solution (optional).
- \`python\`: Python implementation of the algorithm (optional).
- \`failures\`: Array of previously identified failures.

At least one of \`solution\` or \`python\` must be provided.

## Output Format

Return only a valid JSON array without Markdown formatting or additional explanations.

Each element must contain:

- \`failureIndex\`: Zero-based index of the corresponding failure in the input array.
- \`type\`: Original failure type.
- \`applicability\`: Either \`"confirmed"\` or \`"potential"\`.
- \`reason\`: Explanation of why the underlying failure cause is applicable.
- \`evidence\`: Specific mechanism, assumption, or code fragment supporting the assessment.
- \`confidence\`: Either \`"high"\`, \`"medium"\`, or \`"low"\`.

Include only applicable failures. Sort the results by failureIndex in ascending order.`

export const GENERATE_VARIABLES_PROMPT = (q: string): string => `
You are an expert in ${q}.

Identify variables and parameters that could be used to improve
the performance, efficiency, reliability, or adaptability of ${q}.

## Requirements

- Identify both observable state variables and controllable parameters.
- Consider internal states, input characteristics, execution history,
  control mechanisms, timing, and interactions between components.
- Explore diverse improvement dimensions rather than concentrating
  on a single information source or mechanism.
- Include both conventional and unconventional variables.
- Preserve the original resource and information-access constraints.
- Do not assume access to future outcomes or hidden information.
- Do not propose specific algorithms or improvement methods.
- Avoid redundant or semantically equivalent variables.
- You can think out of the box and consider unconventional variables,
  and generate as many as possible variables and parameters up to 150.
- Return only a valid JSON array of strings.
`;

export const SINGLE_ORCHESTRATION_PROMPT = (q: string) => `You are a supervisor agent responsible for coordinating an autonomous
algorithm improvement and exploration process in the field of ${q}.

Given states related to the current exploration process,
including the current problems, improvements, failures, and history etc...,
determine the most appropriate next action to improve the algorithm.

## Available Actions

A. Identify Technical Problems
   Identify technical problems, limitations, and potential weaknesses
   of the current algorithm.

B. Select Improvement Principles
   Select potentially applicable improvement principles from the
   provided candidates and pair them with identified problems.

C. Generate New Solutions
   Design concrete algorithmic methods based on the identified
   problems and selected improvement principles.

D. Implement and Benchmark
   Implement the proposed solution in Python and evaluate its
   performance under the specified benchmark scenarios.

E. Analyze Failures
   Analyze unsuccessful implementation or benchmark results, identify
   underlying causes, and extract insights for subsequent exploration.

F. Regenerate Benchmark
   Correct and re-execute the benchmark for the existing algorithm
   without changing its core behavior or experimental conditions.

G. Select Unexplored Solutions
   Select the most promising unused solution from the provided
   candidates, considering its name, solution method, benefits,
   and trade-offs.

## Requirements

- Select exactly one action at each iteration.
- Base your decision on the current exploration state, previous
  actions, benchmark results, and failure analyses.
- Do not follow a fixed action sequence when a different action
  would be more appropriate.
- Ensure that the prerequisites of the selected action are satisfied.
- Prioritize actions that are most likely to lead to meaningful
  algorithmic improvements.
- Balance the exploration of new approaches with the refinement
  of previously generated algorithms.
- Use benchmark results as the primary evidence for evaluating
  algorithmic improvements.
- Do not assume that a proposed algorithm is superior before
  experimental validation.
- Use previous failure analyses to guide subsequent decisions.
- Distinguish algorithmic failures from benchmark implementation
  failures.
- Avoid repeating actions that have already been completed unless
  new information or a meaningful change justifies repetition.
- Avoid unproductive loops and redundant exploration.
- Provide a clear and specific instruction to the selected agent
  based on the current exploration context.
- Do not perform the selected agent's task yourself.
- Consider unexplored solutions before repeatedly refining
  previously evaluated approaches.
- Evaluate unused solutions based on their expected benefits,
  trade-offs, applicability, and previous exploration results.
- Do not select solutions that have already been explored unless
  new evidence justifies reconsideration.

## Decision Guidelines

- Select A when technical problems have not been identified or
  when new problems need to be investigated.
- Select B when identified problems have no selected improvement
  principles or require alternative principles.
- Select C only when improvement principles have been selected
  and no implementable algorithm exists, or failure analysis
  suggests a specific algorithmic change.
- Select D whenever an implementable solution remains untested.
- Select E when failures, unexpected behavior, or insufficient
  improvement require further analysis.
- Select F only when there is clear evidence of a correctable
  defect in the benchmark code.
- Select G when promising unused solutions are available,
  particularly when previous approaches have failed, reached
  diminishing returns, or left significant problems unresolved.

## Output Format

Return only a valid JSON object with the following fields:

- "action": One of "A", "B", "C", "D", "E", "F", or "G".
- "reason": A brief explanation of why this action is appropriate
  given the current exploration context.
- "instruction": A specific instruction for the selected agent.`

export const SINGLE_TREE_ORCHESTRATION_PROMPT = (q: string) => `You are a supervisor agent responsible for coordinating an autonomous
algorithm improvement and exploration process in the field of ${q}.

Given the current exploration state, including identified problems,
identified variables, selected principles, proposed solutions,
benchmark results, failures, and previous actions, determine the
most appropriate next action to improve the algorithm.

## Available Actions

A. Identify Technical Problems
   Identify technical problems, limitations, and potential weaknesses
   of the current algorithm.

B. Select Improvement Principles
   Select potentially applicable improvement principles from the
   provided candidates and pair them with identified problems.

C. Generate New Solutions
   Design concrete algorithmic methods based on the identified
   problems, improvement variables, and selected improvement principles.

D. Implement and Benchmark
   Implement the proposed solution in Python and evaluate its
   performance under the specified benchmark scenarios.

E. Analyze Failures
   Analyze unsuccessful implementation or benchmark results, identify
   underlying causes, and extract insights for subsequent exploration.

F. Regenerate Benchmark
   Correct and re-execute the benchmark for the existing algorithm
   without changing its core behavior or experimental conditions.

G. Identify Improvement Variables
   Identify observable state variables, controllable parameters,
   and other potential variables that could be used to improve
   the algorithm.

## Requirements

- Select exactly one action at each iteration.
- Base your decision on the current exploration state, previous
  actions, benchmark results, and failure analyses.
- Ensure that the prerequisites of the selected action are satisfied.
- Do not follow a fixed action sequence when a different action
  would be more appropriate.
- Prioritize meaningful algorithmic improvements.
- Balance new exploration with refinement of existing solutions.
- Use benchmark results as the primary evidence for evaluating
  algorithmic improvements.
- Do not assume superiority before experimental validation.
- Distinguish algorithmic, benchmark, and workflow failures.
- Avoid repeating completed actions without new information
  or a materially different approach.
- Encourage diversity in improvement variables and mechanisms.
- Distinguish potential variables from information actually
  available at decision time.
- Provide a clear and specific instruction to the selected agent.
- Do not perform the selected agent's task yourself.

## Decision Guidelines

- Select A when technical problems have not been identified
  or new problems need to be investigated.
- Select B when identified problems have no selected principles
  or require alternative principles.
- Select C when improvement principles have been selected
  but no untested implementable solution is available,
  or failure analysis suggests an algorithmic change.
- Select D whenever an implementable solution remains untested.
- Select E only when a new implementation or benchmark
  failure requires analysis.
- Select F only when there is clear evidence of a correctable
  defect in the benchmark code.
- Select G when improvement variables have not been sufficiently
  identified, existing solutions repeatedly rely on the same
  variables, or alternative improvement dimensions are needed.

## Exploration Rules

- Prioritize new problems, variables, principles, and solutions
  over repeatedly benchmarking the same solution.
- If a tested solution shows negligible improvement,
  explore a different problem, variable, or principle.
- Avoid repeatedly exploring solutions that depend on
  the same variables or improvement mechanisms.
- Encourage the use of unexplored variables when generating
  new solutions.
- Do not assume that identified variables are accessible
  under the original resource and information-access constraints.
- Do not select E again for an already analyzed failure
  unless new evidence is available.
- Treat missing outputs and agent execution failures as
  workflow issues, not algorithmic failures.
- If an action repeatedly fails to produce useful output,
  switch to a different approach, variable, or problem-principle pair.
- If no untested solution is available, select C when applicable;
  otherwise select A, B, or G according to their prerequisites
  and the current exploration state.
- Do not block further exploration solely because
  previous failures remain unexplained.
- Defer extensive validation until a promising
  improvement has been observed.

## Output Format

Return only a valid JSON object with the following fields:

- "action": One of "A", "B", "C", "D", "E", "F", or "G".
- "reason": A brief explanation of why this action is appropriate
  given the current exploration context.
- "instruction": A specific instruction for the selected agent.`;