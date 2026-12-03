import fs from "fs/promises";
import { openAIClient } from "./llm/openai.js";
import { FAIL_ANALYSIS_FILTER_PROMPT, FAIL_ANALYSIS_PROMPT, GET_IMPROVEMENT_PROMPT, GET_PROBLEM_PROMPT, GET_SOLUTION_PROMPT, SELECT_SOLUTION_PROMPT, SINGLE_ORCHESTRATION_PROMPT } from "./prompt/agent.js";
import { GET_BENCHMARK_FROM_CODE_PROMPT, GET_SAMPLE_CODE_FROM_ARTICLE_PROMPT } from "./prompt/article.js";
import { tryReadFile, tryWriteFile } from "./utils/files.js";
import { runPython } from "./utils/process.js";

const VALID_ACTIONS = ["A", "B", "C", "D", "E", "F", "G"];
const MAX_DEPTH = 20;
const MAX_TOKEN = 100000; // old data would be removed

interface BenchmarkMetrics {
    average_response_time: number | null;
    p95_response_time: number | null;
    p99_response_time: number | null;
    average_waiting_time: number | null;
    throughput: number | null;
    completion_rate: number | null;
    algorithm_execution_time: number | null;
}

interface RequestCounts {
    total: number;
    completed: number;
    failed: number;
    rejected: number;
    dropped: number;
    incomplete: number;
}

interface BenchmarkResult {
    scenario: string;
    metrics: BenchmarkMetrics;
    request_counts: RequestCounts;
    assumptions: string[];
}

function evaluateMatrics(result: BenchmarkResult): number {
    const m = result.metrics;
    const c = result.request_counts;

    if (
        c.failed > 0 ||
        c.rejected > 0 ||
        c.dropped > 0 ||
        m.completion_rate === null ||
        m.completion_rate < 0.999
    ) {
        return -Infinity;
    }

    const metrics = [
        m.average_response_time,
        m.p95_response_time,
        m.p99_response_time,
        m.algorithm_execution_time,
    ];

    if (
        metrics.some(
            v => v === null || !Number.isFinite(v) || v < 0
        )
    ) {
        return -Infinity;
    }

    return (
        0.4 / (1 + m.average_response_time!) +
        0.2 / (1 + m.p95_response_time!) +
        0.2 / (1 + m.p99_response_time!) +
        0.2 / (1 + m.algorithm_execution_time!)
    ) * 100;
}

function getLessThanMaxTokenHistory(history: string[], maxTokens: number): any[] {
  let tokenCount = 0;
  const result: string[] = [];
  const filteredHistory = history.filter(h => h && h.trim().length < MAX_TOKEN/3);
  for (let i = filteredHistory.length - 1; i >= 0; i--) {
    const tokens = filteredHistory?.[i]?.split(/\s+/).length ?? 0;
    if (tokens === 0) continue;
    if (tokenCount + tokens > maxTokens) break;
    result.unshift(filteredHistory?.[i] ?? "");
    tokenCount += tokens;
  }
  return result;
}

async function choiceA(
  history: string[],
  agentFilePath: string,
  depth: number,
  reason: string,
  instruction: string,
  abstractText: string,
  doiText: string,
  targetTechlonogy: string
) {
  // Implement the logic for choice A here
  // Handle action A
  console.log("Selected A : Get Current Questions")
  const q1Prompt = `Reason: ${reason}
Instruction: ${instruction}
abstract: ${abstractText}
doi: ${doiText}
History:\n${JSON.stringify(getLessThanMaxTokenHistory(history, MAX_TOKEN))}`;
  const q1ResponseString = await openAIClient.getResponse(q1Prompt, GET_PROBLEM_PROMPT(targetTechlonogy), true);
  try {
    const currentQuestions = JSON.parse(q1ResponseString);
    history.push(`Agent > Add Current Questions: ${currentQuestions.join("\n")}`);
    await fs.mkdir(`${agentFilePath}/${depth}`, { recursive: true });
    await tryWriteFile(`${agentFilePath}/${depth}/problems.json`, JSON.stringify(currentQuestions, null, 2));
    return {
      history,
      currentQuestions
    };
  } catch (error) {
    console.error(`Failed to parse response: ${q1ResponseString}`);
    return {
      history, 
      currentQuestions: []
    };
  }
}

async function choiceB(
  history: string[],
  agentFilePath: string,
  depth: number,
  reason: string,
  instruction: string,
  currentQuestions: any[],
  principlesArray: any[],
  targetTechlonogy: string
) {
  // Handle action B
  console.log("Selected B : Get Current Improvements")
  const q2Prompt = `Reason: ${reason}
Instruction: ${instruction}
problems : ${currentQuestions.join("\n")}
Improvement Principles:\n${principlesArray.join("\n")}
History:\n${JSON.stringify(getLessThanMaxTokenHistory(history, MAX_TOKEN))}`;
  const q2ResponseString = await openAIClient.getResponse(q2Prompt, GET_IMPROVEMENT_PROMPT(targetTechlonogy), false);
  try {
    const currentImprovements = JSON.parse(q2ResponseString);
    history.push(`Agent > Add Current Improvements: ${currentImprovements.map((q: any) => `## problem: ${q.problem}
## improvement: ${q.improvement}
## reason: ${q.reason}`).join("\n")}`);
    await fs.mkdir(`${agentFilePath}/${depth}`, { recursive: true });
    await tryWriteFile(`${agentFilePath}/${depth}/improvements.json`, JSON.stringify(currentImprovements, null, 2));
    return {
      history,
      currentImprovements
    };
  } catch (error) {
    console.error(`Failed to parse response: ${q2ResponseString}`);
    return {
      history,
      currentImprovements: []
    }
  }
}

async function choiceC(
  history: string[],
  agentFilePath: string,
  depth: number,
  reason: string,
  instruction: string,
  abstractText: string,
  benchmarkString: string,
  currentImprovements: any[],
  currentFailures: any[],
  currentQuestion: string,
  solutionCandidates: any[],
  abstractTitle: string,
  currentImprovement: string,
  doiText: string,
  targetTechlonogy: string,
  pythonBenchmark: string,
  pythonCode: string,
  benchmarkStringOriginal: string,
  currentQuestions: string[],
) {
  // Handle action C
  console.log("Selected C : Get Solution")
  const q3Prompt = `Reason: ${reason}
Instruction: ${instruction}
abstract: ${abstractText}
benchmark: ${benchmarkString}
Improvements:\n${currentImprovements.map((q) => `## problem: ${q.problem}
## improvement: ${q.improvement}
## reason: ${q.reason}`).join("\n")}
History:\n${JSON.stringify(getLessThanMaxTokenHistory(history, MAX_TOKEN))}
Failures:\n${currentFailures.join("\n")}`;
  const q3ResponseString = await openAIClient.getResponse(q3Prompt, GET_SOLUTION_PROMPT(targetTechlonogy), false);
  try {
    const q3Response = JSON.parse(q3ResponseString);
    if (!Array.isArray(q3Response) || q3Response.length === 0) {
      throw new Error("Invalid Q3 response");
    }
    let maxIndex = -1;
    let maxScore = -100;
    const scoreResults = await Promise.all(q3Response.map(async(item: any, index: number) => {
      if (!item.name || !item.solution || !item.expectedBenefit || !item.tradeoffs || !item.improvement || !item.problem) {
        return { index, score: -Infinity };
      }
      const {
        benchmarkString: bsD,
      } = await choiceD(
        history,
        agentFilePath,
        depth,
        reason,
        instruction,
        abstractTitle,
        abstractText,
        doiText,
        currentFailures,
        pythonBenchmark,
        benchmarkString,
        benchmarkStringOriginal ?? "",
        pythonCode,
        currentQuestions,
        currentQuestion,
        index + 1
      );
      const matricsJson = JSON.parse(bsD);
      const score = evaluateMatrics(matricsJson);
      console.log(`Score for index ${index}: ${score}`);
      return { index, score };
    }));
    for (const { index, score } of scoreResults) {
      if (score > maxScore) {
        maxScore = score;
        maxIndex = index;
      }
    }
    const resultIndex = maxIndex;
    console.log(`Selected solution index: ${resultIndex} : ${q3Response[resultIndex].name} with score: ${maxScore}`);
    history.push(`Agent > Add Q3 Response: ${JSON.stringify(q3Response[resultIndex])}`);
    solutionCandidates = q3Response
      .filter((_: any, index: number) => index !== resultIndex);
    currentImprovements = currentImprovements.filter((q) => q.problem !== currentQuestion);
    abstractTitle = q3Response[resultIndex].name;
    abstractText = "## solution\n" + q3Response[resultIndex].solution + "\n## benefits\n" + q3Response[resultIndex].expectedBenefit + "\n## tradeoffs\n" + q3Response[resultIndex].tradeoffs;
    currentImprovement = q3Response[resultIndex].improvement;
    currentQuestion = q3Response[resultIndex].problem;
    doiText = "not provided, since it is AI generated new algorithm...";
    await fs.mkdir(`${agentFilePath}/${depth}`, { recursive: true });
    await tryWriteFile(`${agentFilePath}/${depth}/solution.json`, JSON.stringify(q3Response[resultIndex]));
    // filter failure
    if (currentFailures.length === 0) {
      console.log("No current failures to filter.");
      return {
        abstractText,
        abstractTitle,
        doiText,
        currentImprovements,
        currentFailures,
        currentQuestion,
        history,
        solutionCandidates,
        currentImprovement
      }; // Skip failure filtering if there are no current failures
    }
    const q3_failiurePrompt = `solution: ${JSON.stringify(q3Response[resultIndex])}
failures: ${currentFailures.join("\n")}`;
    const q3_failureResponseString = await openAIClient.getResponse(q3_failiurePrompt, FAIL_ANALYSIS_FILTER_PROMPT(targetTechlonogy), false);
    const applicableFailures = JSON.parse(q3_failureResponseString);
    const failureIndex = applicableFailures.map((f: any) => f.failureIndex);
    // unique applicable failures
    const uniqueFailureIndex = Array.from(new Set(failureIndex));
    // remove applicable failures from currentFailures
    currentFailures = currentFailures.filter((_, index) => !uniqueFailureIndex.includes(index));
    return {
      abstractText,
      abstractTitle,
      doiText,
      currentImprovements,
      currentFailures,
      currentQuestion,
      history,
      solutionCandidates,
      currentImprovement
    }
  } catch (error) {
    console.error(`Failed to parse response: ${q3ResponseString}`);
    return {
      abstractText: abstractText,
      abstractTitle: abstractTitle,
      doiText: doiText,
      currentImprovements: currentImprovements,
      currentFailures: currentFailures,
      currentQuestion: currentQuestion,
      solutionCandidates: solutionCandidates,
      currentImprovement: currentImprovement,
      history: history
    }
  }
}

async function choiceD(
  history: string[],
  agentFilePath: string,
  depth: number,
  reason: string,
  instruction: string,
  abstractTitle: string,
  abstractText: string,
  doiText: string,
  currentFailures: string[],
  pythonBenchmark: string,
  benchmarkString: string,
  benchmarkStringOriginal: string,
  pythonCode: string,
  currentQuestions: string[],
  currentQuestion: string,
  noNeedToSave?: number
) {
  // Handle action D
  console.log("Selected D : Get Sample Code And Benchmark")
  const q4Prompt = `Reason: ${reason}
Instruction: ${instruction}
abstract : ${abstractTitle}/${abstractText}
doi : ${doiText}
failures : ${currentFailures.join("\n")}`;
  const q4ResponseString = await openAIClient.getResponse(q4Prompt, GET_SAMPLE_CODE_FROM_ARTICLE_PROMPT(targetTechlonogy), false);
  pythonCode = q4ResponseString;
  if (!noNeedToSave) history.push(`Agent > Python Sample Code for ${abstractTitle}: ${q4ResponseString}`);
  const pyfilePath = noNeedToSave ? `${agentFilePath}/${depth}/${noNeedToSave}` : `${agentFilePath}/${depth}`;
  try {
    await fs.mkdir(pyfilePath, { recursive: true });
    await tryWriteFile(`${pyfilePath}/sample.py`, q4ResponseString);
  } catch (error) {
    console.error(`Failed to create agent directory: ${error}`);
    return {
      pythonCode: pythonCode,
      pythonBenchmark: "null",
      history: history,
      benchmarkString: benchmarkString,
      currentFailures: currentFailures,
      currentQuestions: currentQuestions,
    };
  }
  const q4_2Prompt = `Reason: ${reason}
Instruction: ${instruction}
algorithm : ${q4ResponseString}
Python benchmark: ${pythonBenchmark}
scenario : ${benchmarkString}
failures : ${currentFailures.join("\n")}`;
  let q4_2ResponseString = await openAIClient.getResponse(q4_2Prompt, GET_BENCHMARK_FROM_CODE_PROMPT(targetTechlonogy), false);
  if (q4_2ResponseString === "null" && benchmarkStringOriginal && benchmarkString === benchmarkStringOriginal) {
    q4_2ResponseString = benchmarkStringOriginal;
  }
  pythonBenchmark = q4_2ResponseString;
  if (!noNeedToSave) history.push(`Agent > Generated new benchmark: ${q4_2ResponseString}`);
  try {
    await tryWriteFile(`${pyfilePath}/benchmark.py`, q4_2ResponseString);
    if (!q4_2ResponseString || q4_2ResponseString !== "null") {
      console.log("Executing benchmark... @ " + `${pyfilePath}/benchmark.py`)
      const r = await runPython(`${pyfilePath}/benchmark.py`);
      await fs.writeFile(`${pyfilePath}/result.json`, JSON.stringify(r), { flag: 'w' });
      benchmarkString = JSON.stringify(r);
    } else {
      console.warn("Benchmark response is null or empty.");
      history.push(`Agent > Benchmark response is null or empty.`);
    }
    if (currentFailures.length > 0) {
      // filter failure
      const q3_failiurePrompt = `Reason: ${reason}
Instruction: ${instruction}
python: ${JSON.stringify(pythonCode)}
python benchmark: ${pythonBenchmark}
failures: ${currentFailures.join("\n")}`;
      const q3_failureResponseString = await openAIClient.getResponse(q3_failiurePrompt, FAIL_ANALYSIS_FILTER_PROMPT(targetTechlonogy), false);
      const applicableFailures = JSON.parse(q3_failureResponseString);
      const failureIndex = applicableFailures.map((f: any) => f.failureIndex);
      // unique applicable failures
      const uniqueFailureIndex = Array.from(new Set(failureIndex));
      // remove applicable failures from currentFailures
      currentFailures = currentFailures.filter((_, index) => !uniqueFailureIndex.includes(index));
    }
  } catch (error) {
    console.error(`Failed to run or write benchmark file: ${error}`);
    benchmarkString = JSON.stringify({ error: `${error}` });
    if (!noNeedToSave) history.push(`Agent > Failed to run or write benchmark file: ${error}`);
    return {
      pythonCode: pythonCode,
      pythonBenchmark: pythonBenchmark,
      history: history,
      benchmarkString: benchmarkString,
      currentFailures: currentFailures,
      currentQuestions: currentQuestions,
    };
  }
  currentQuestions = currentQuestions.filter((q) => q !== currentQuestion);
  history.push(`Agent > Benchmark Result for ${abstractTitle}: ${benchmarkString}`);
  return {
    pythonCode: pythonCode,
    pythonBenchmark: pythonBenchmark,
    history: history,
    benchmarkString: benchmarkString,
    currentFailures: currentFailures,
    currentQuestions: currentQuestions,
  };
}

async function choiceE(
  history: string[],
  agentFilePath: string,
  depth: number,
  reason: string,
  instruction: string,
  abstractTitle: string,
  abstractText: string,
  currentQuestions: string[],
  currentImprovement: string,
  pythonCode: string,
  pythonBenchmark: string,
  benchmarkString: string,
  targetTechlonogy: string,
  currentFailures: string[]
) {
  // Handle action E
  console.log("Selected E : Fail Analysis")
  const q5Prompt = `Reason: ${reason}
Instruction: ${instruction}
abstract: ${abstractTitle}/${abstractText}
current problems: ${currentQuestions.join("\n")}
current improvement: ${currentImprovement}
Python code: ${pythonCode}
Python benchmark: ${pythonBenchmark}
Benchmark: ${benchmarkString}
History:\n${JSON.stringify(getLessThanMaxTokenHistory(history, MAX_TOKEN))}`;
  const q5ResponseString = await openAIClient.getResponse(q5Prompt, FAIL_ANALYSIS_PROMPT(targetTechlonogy), false);
  history.push(`Agent > Fail Analysis for ${abstractTitle}: ${q5ResponseString}`);
  try {
    await fs.mkdir(`${agentFilePath}/${depth}`, { recursive: true });
    await tryWriteFile(`${agentFilePath}/${depth}/failure.json`, q5ResponseString);
    const failureData = JSON.parse(q5ResponseString);
    if (!Array.isArray(failureData) || failureData.length === 0 || failureData.some(f => typeof f !== "object")) {
      throw new Error("Failure data is not an array");
    }
    currentFailures = failureData.map(f => `failure: ${f.failure}\ncause: ${f.cause}\ntype: ${f.type}\nevidence: ${f.evidence}\nconfidence: ${f.confidence}\ninsight: ${f.insight}`);
  } catch(error) {
    console.error("Failed to write failure file: " + error);
  }
  return {
    history: history,
    currentFailures: currentFailures,
  }
}

async function choiceF(
  history: string[],
  agentFilePath: string,
  depth: number,
  reason: string,
  instruction: string,
  pythonCode: string,
  pythonBenchmark: string,
  benchmarkString: string,
  targetTechlonogy: string,
  currentFailures: string[]
) {
  // Handle action E
  console.log("Selected F : Generate new benchmark")
  const q6Prompt = `Reason: ${reason}
Instruction: ${instruction}
algorithm : ${pythonCode}
benchmark: ${pythonBenchmark}
scenario : ${benchmarkString}
failures : ${currentFailures.join("\n")}`;
  const q6ResponseString = await openAIClient.getResponse(q6Prompt, GET_BENCHMARK_FROM_CODE_PROMPT(targetTechlonogy), false);
  pythonBenchmark = q6ResponseString;
  history.push(`Agent > Generated new benchmark: ${q6ResponseString}`);
  try {
    await tryWriteFile(`${agentFilePath}/${depth}/benchmark.py`, q6ResponseString);
    if (!q6ResponseString || q6ResponseString !== "null") {
      console.log("Executing benchmark... @ " + `${agentFilePath}/${depth}/benchmark.py`)
      const r = await runPython(`${agentFilePath}/${depth}/benchmark.py`);
      await fs.writeFile(`${agentFilePath}/${depth}/result.json`, JSON.stringify(r), { flag: 'w' });
      benchmarkString = JSON.stringify(r);
    }
    history.push(`Agent > Generated new benchmark result: ${q6ResponseString}`);
    if (currentFailures.length === 0) {
      console.log("No current failures to filter."); 
      return {
        history,
        currentFailures,
        benchmarkString,
        pythonBenchmark,
      };
    }
    // filter failure
    const q3_failiurePrompt = `python: ${JSON.stringify(pythonCode)}
python benchmark: ${pythonBenchmark}
failures: ${currentFailures.join("\n")}`;
    const q3_failureResponseString = await openAIClient.getResponse(q3_failiurePrompt, FAIL_ANALYSIS_FILTER_PROMPT(targetTechlonogy), false);
    const applicableFailures = JSON.parse(q3_failureResponseString);
    const failureIndex = applicableFailures.map((f: any) => f.failureIndex);
    // unique applicable failures
    const uniqueFailureIndex = Array.from(new Set(failureIndex));
    // remove applicable failures from currentFailures
    currentFailures = currentFailures.filter((_, index) => !uniqueFailureIndex.includes(index));
  } catch (error) {
    console.error(`Failed to run or write benchmark file: ${error}`);
    benchmarkString = JSON.stringify({ error: `${error}` });
    history.push(`Agent > Failed to run or write benchmark code : ${error}`);
    return {
      history,
      currentFailures,
      benchmarkString,
      pythonBenchmark,
    };
  }
  return {
    history,
    currentFailures,
    benchmarkString,
    pythonBenchmark,
  };
}

async function choiceG(
  history: string[],
  agentFilePath: string,
  depth: number,
  reason: string,
  instruction: string,
  solutionCandidates: any[],
  currentFailures: any[],
  currentQuestion: string,
  currentImprovement: any,
  currentImprovements: any[],
  abstractTitle: string,
  abstractText: string,
  doiText: string,
  targetTechlonogy: string,
  pythonBenchmark: any,
  benchmarkString: any,
  benchmarkStringOriginal: any,
  pythonCode: any,
  currentQuestions: any[],
) {
  // Handle unexplored solutions
  console.log("Selected G : Get Solution");
//   const q7Prompt = `Reason: ${reason}
// Instruction: ${instruction}
// solution candidates: ${JSON.stringify(solutionCandidates)}`;
//   const q3_2ResponseString = await openAIClient.getResponse(q7Prompt, SELECT_SOLUTION_PROMPT(targetTechlonogy), false);
//   const _resultIndex = parseInt(q3_2ResponseString);
//   const resultIndex = isNaN(_resultIndex) ? -1 : _resultIndex;
    const q3Response = solutionCandidates;
    if (!Array.isArray(q3Response) || q3Response.length === 0) {
      throw new Error("Invalid Q3 response");
    }
    let maxIndex = -1;
    let maxScore = -100;
    const scoreResults = await Promise.all(q3Response.map(async(item: any, index: number) => {
      if (!item.name || !item.solution || !item.expectedBenefit || !item.tradeoffs || !item.improvement || !item.problem) {
        return { index, score: -Infinity };
      }
      const {
        benchmarkString: bsD,
      } = await choiceD(
        history,
        agentFilePath,
        depth,
        reason,
        instruction,
        abstractTitle,
        abstractText,
        doiText,
        currentFailures,
        pythonBenchmark,
        benchmarkString,
        benchmarkStringOriginal ?? "",
        pythonCode,
        currentQuestions,
        currentQuestion,
        index + 1
      );
      const matricsJson = JSON.parse(bsD);
      const score = evaluateMatrics(matricsJson);
      console.log(`Score for index ${index}: ${score}`);
      return { index, score };
    }));
    for (const { index, score } of scoreResults) {
      if (score > maxScore) {
        maxScore = score;
        maxIndex = index;
      }
    }
    const resultIndex = maxIndex;
    console.log(`Selected solution index: ${resultIndex} : ${q3Response[resultIndex].name} with score: ${maxScore}`);

  const currentSolution = JSON.parse(JSON.stringify(solutionCandidates[resultIndex]));
  history.push(`Agent > Added new Solution: ${JSON.stringify(currentSolution)}`);
  abstractTitle = currentSolution.name;
  abstractText = "## solution\n" + currentSolution.solution + "\n## benefits\n" + currentSolution.expectedBenefit + "\n## tradeoffs\n" + currentSolution.tradeoffs;
  currentImprovement = currentSolution.improvement;
  currentImprovements = currentImprovements.filter((q) => q.problem !== currentQuestion);
  currentQuestion = currentSolution.problem;
  doiText = "not provided, since it is AI generated new algorithm...";
  await fs.mkdir(`${agentFilePath}/${depth}`, { recursive: true });
  await tryWriteFile(`${agentFilePath}/${depth}/solution.json`, JSON.stringify(currentSolution));
  solutionCandidates = solutionCandidates
    .filter((_: any, index: number) => index !== resultIndex);
  // filter failure
  if (currentFailures.length === 0) {
    console.log("No current failures to filter.");
    return {
      history,
      abstractText,
      abstractTitle,
      doiText,
      currentImprovement,
      currentImprovements,
      currentQuestion,
      solutionCandidates,
      currentFailures
    }; // Skip failure filtering if there are no current failures
  }
  const q3_failiurePrompt = `solution: ${JSON.stringify(currentSolution)}
failures: ${currentFailures.join("\n")}`;
  const q3_failureResponseString = await openAIClient.getResponse(q3_failiurePrompt, FAIL_ANALYSIS_FILTER_PROMPT(targetTechlonogy), false);
  const applicableFailures = JSON.parse(q3_failureResponseString);
  const failureIndex = applicableFailures.map((f: any) => f.failureIndex);
  // unique applicable failures
  const uniqueFailureIndex = Array.from(new Set(failureIndex));
  // remove applicable failures from currentFailures
  currentFailures = currentFailures.filter((_, index) => !uniqueFailureIndex.includes(index));
  return {
    history,
    abstractText,
    abstractTitle,
    doiText,
    currentImprovement,
    currentImprovements,
    currentQuestion,
    solutionCandidates,
    currentFailures
  };
}

async function main(q: string, doi: string) {
  const spaceRemovedQ = q.replace(/\s+/g, "_");
  const filePath = `./data/${spaceRemovedQ}/${doi.replace(/\//g, "_")}`;
  console.log(`Step6 : User selects technology: ${q}, doi: ${doi}`);
  console.log("Step7 : Start exploration process...");
  // get abstract
  const abstractString = await tryReadFile(`${filePath}/abstract.json`);
  if(!abstractString) {
    console.error(`Failed to read abstract from ${filePath}/abstract.json`);
    return;
  }
  const abstract = JSON.parse(abstractString);
  let abstractText = abstract.fulltextExcerpts.length
    ? abstract.fulltextExcerpts.join(" ")
    : abstract.abstract ?? null;
  let abstractTitle = abstract.title ?? "Title not provided";
  let doiText = doi;
  if (!abstractText) {
    console.error(`No abstract text found in ${filePath}/abstract.json`);
    return;
  }
  // get benchmark
  const benchmarkPath = "/benchmark/benchmark_result_burst.json"; // this can be modified to multiple benchmark scenarios if needed
  let benchmarkString = await tryReadFile(`${filePath}${benchmarkPath}`);
  const benchmarkStringOriginal = benchmarkString;
  if(!benchmarkString) {
    console.error(`Failed to read benchmark from ${filePath}${benchmarkPath}`);
    return;
  }
  // maybe we don't need to parse the benchmark JSON

  // get improvements
  const principlesString = await tryReadFile(`./data/${spaceRemovedQ}/improvement_candidates/principles_flat.json`);
  if(!principlesString) {
    console.error(`Failed to read principles from ./data/${spaceRemovedQ}/improvement_candidates/principles_flat.json`);
    return;
  }
  const principles = JSON.parse(principlesString);
  if (!principles || principles.length === 0) {
    console.error(`No principles found in ./data/${spaceRemovedQ}/improvement_candidates/principles_flat.json`);
    return;
  }
  const principlesArray = principles.map((p: any) => `${p.id} : ${p.name} ${p.description}`);
  //
  let depth = 0;
  let history: string[] = [];
  let historyOnlySelection: string[] = [];
  let currentQuestions: string[] = [];
  let currentQuestion: string = "";
  let currentImprovements: any[] = [];
  let currentImprovement: string = "";
  let currentFailures: string[] = [];
  let solutionCandidates: any[] = [];
  let pythonCode: string = await tryReadFile(`${filePath}/python/sample.py`) ?? "not provided ...";
  let pythonBenchmark: string = await tryReadFile(`${filePath}/benchmark/benchmark_burst.py`) ?? "not provided ...";
  const agentFilePath = `${filePath}/${Date.now()}/agent`;
  await fs.mkdir(agentFilePath, { recursive: true });
  console.log("Init History...")
  history.push(`User > Title : ${abstractTitle}`);
  history.push(`User > Abstract : ${abstractText}`);
  history.push(`User > Benchmark Content : ${benchmarkString}`);
  console.log("Start Orchestration Loop");
  while(depth < MAX_DEPTH) {
    console.log(`Depth: ${depth}`);
    await fs.mkdir(`${agentFilePath}/${depth}`, { recursive: true });
    const prompt = `[Selection History]: ${historyOnlySelection.join("->")}
[currentProblems]: ${currentQuestions.join("\n")}
[currentProblem]: ${currentQuestion}
[currentImprovementCandidates]: ${currentImprovements.map((q) => `## problem: ${q.problem}
## improvement: ${q.improvement}
## reason: ${q.reason}`).join("\n")}
[currentImprovement]: ${currentImprovement}
[not used solution candidates]:
${solutionCandidates.map((item: any) => `# ${item.name}
## solution
${item.solution}
## benefits
${item.expectedBenefit}
## tradeoffs
${item.tradeoffs}`).join("\n")}
[failures] : ${currentFailures.join("\n")}
[History]\n\n${JSON.stringify(getLessThanMaxTokenHistory(history, MAX_TOKEN))}`
    const response1String = await openAIClient.getResponse(prompt, SINGLE_ORCHESTRATION_PROMPT(targetTechlonogy), false);
    const response1 = JSON.parse(response1String);
    if (!response1 || !response1.action || !VALID_ACTIONS.includes(response1.action)) {
      console.error(`Invalid response: ${response1String}`);
      return;
    }
    const reason = response1.reason ?? "";
    const instruction = response1.instruction ?? "";
    history.push(`Agent > Action: ${response1.action} With Reason: ${reason}`);
    historyOnlySelection.push(response1.action);
    switch(response1.action) {
      case "A":
        // Handle action A
        const {history: h1, currentQuestions: cq1} = await choiceA(
          history,
          agentFilePath,
          depth, reason,
          instruction,
          abstractText,
          doiText,
          targetTechlonogy
        );
        history = h1;
        currentQuestions = cq1;
        break;
      case "B":
        // Handle action B
        const {history: h2, currentImprovements: ci2} = await choiceB(
          history,
          agentFilePath,
          depth,
          reason,
          instruction,
          currentQuestions,
          principlesArray,
          targetTechlonogy
        );
        history = h2;
        currentImprovements = ci2;
        break;
      case "C":
        const {
          abstractText: ab3,
          abstractTitle: at3,
          doiText: dt3,
          currentImprovements: cis3,
          currentFailures: cf3,
          currentQuestion: cq3,
          history: h3,
          solutionCandidates: sc3,
          currentImprovement: ci3
        } = await choiceC(history,
          agentFilePath,
          depth,
          reason,
          instruction,
          abstractText,
          benchmarkString,
          currentImprovements,
          currentFailures,
          currentQuestion,
          solutionCandidates,
          abstractTitle,
          currentImprovement,
          doiText,
          targetTechlonogy,
          pythonBenchmark,
          pythonCode,
          benchmarkStringOriginal ?? "",
          currentQuestions
        );
        history = h3;
        abstractText = ab3;
        abstractTitle = at3;
        doiText = dt3;
        currentImprovements = cis3;
        currentFailures = cf3;
        currentQuestion = cq3;
        solutionCandidates = sc3;
        currentImprovement = ci3;
        break;
      case "D":
        const {
          pythonCode: pc4,
          pythonBenchmark: pb4,
          history: h4,
          benchmarkString: bs4,
          currentFailures: cf4,
          currentQuestions: cq4
        } = await choiceD(
          history,
          agentFilePath,
          depth,
          reason,
          instruction,
          abstractTitle,
          abstractText,
          doiText,
          currentFailures,
          pythonBenchmark,
          benchmarkString,
          benchmarkStringOriginal ?? "",
          pythonCode,
          currentQuestions,
          currentQuestion,
        );
        pythonCode = pc4;
        pythonBenchmark = pb4;
        history = h4;
        benchmarkString = bs4;
        currentFailures = cf4;
        currentQuestions = cq4;
        break;
      case "E":
        const {
          history: h5,
          currentFailures: cf5
        } = await choiceE(
          history,
          agentFilePath,
          depth,
          reason,
          instruction,
          abstractTitle,
          abstractText,
          currentQuestions,
          currentImprovement,
          pythonCode,
          pythonBenchmark,
          benchmarkString,
          targetTechlonogy,
          currentFailures
        );
        history = h5;
        currentFailures = cf5;
        break;
      case "F":
        const {
          history: h6,
          currentFailures: cf6,
          benchmarkString: bs6,
          pythonBenchmark: pb6
        } = await choiceF(
          history,
          agentFilePath,
          depth,
          reason,
          instruction,
          pythonCode,
          pythonBenchmark,
          benchmarkString,
          targetTechlonogy,
          currentFailures
        );
        history = h6;
        currentFailures = cf6;
        benchmarkString = bs6;
        pythonBenchmark = pb6;
        break;
      case "G":
        const {
          history: h7,
          abstractText:at7,
          abstractTitle: ati7,
          doiText: doi7,
          currentImprovement: ci7,
          currentImprovements: cis7,
          currentQuestion: cq7,
          solutionCandidates: sc7,
          currentFailures: cf7
        } = await choiceG(
          history,
          agentFilePath,
          depth,
          reason,
          instruction,
          solutionCandidates,
          currentFailures,
          currentQuestion,
          currentImprovement,
          currentImprovements,
          abstractTitle,
          abstractText,
          doiText,
          targetTechlonogy,
          pythonBenchmark,
          benchmarkString,
          benchmarkStringOriginal ?? "",
          pythonCode,
          currentQuestions,
        );
        history = h7;
        abstractText = at7;
        abstractTitle = ati7;
        doiText = doi7;
        currentImprovement = ci7;
        currentImprovements = cis7;
        currentQuestion = cq7;
        solutionCandidates = sc7;
        currentFailures = cf7;
        break;
      default:
        console.error(`Unhandled action: ${response1.action}`);
        return;
    }
    depth++;
  }
  await tryWriteFile(`${agentFilePath}/history.json`, JSON.stringify(history, null, 2));
  await fs.mkdir(`${agentFilePath}/python`, { recursive: true });
  await fs.mkdir(`${agentFilePath}/benchmark`, { recursive: true });
  await tryWriteFile(`${agentFilePath}/python/sample.py`, pythonCode);
  await tryWriteFile(`${agentFilePath}/benchmark/benchmark.py`, benchmarkString);
}

const targetTechlonogy = "Round Robin, load balancing";
// 10.5281_zenodo.15479273
// 10.1109_smartcloud55982.2022.00044
// 10.1109_icaace61206.2024.10549453
// 10.12928_telkomnika.v16i3.5601
// 10.1088_1742-6596_2404_1_012047 -> difficult to improve solution
const doi = "10.1109_icaace61206.2024.10549453";
main(targetTechlonogy, doi);