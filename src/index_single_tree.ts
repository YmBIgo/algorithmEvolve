import fs from "fs/promises";
import { openAIClient } from "./llm/openai.js";
import { FAIL_ANALYSIS_FILTER_PROMPT, FAIL_ANALYSIS_PROMPT, GENERATE_VARIABLES_PROMPT, GET_IMPROVEMENT_PROMPT, GET_PROBLEM_PROMPT, GET_SOLUTION_PROMPT, SINGLE_TREE_ORCHESTRATION_PROMPT } from "./prompt/agent.js";
import { GET_BENCHMARK_FROM_CODE_PROMPT, GET_SAMPLE_CODE_FROM_ARTICLE_PROMPT } from "./prompt/article.js";
import { tryReadFile, tryWriteFile } from "./utils/files.js";
import { runPython } from "./utils/process.js";
import { getCurrentTimestamp } from "./utils/time.js";

const VALID_ACTIONS = ["A", "B", "C", "D", "E", "F", "G"];
const MAX_DEPTH = 35;
const MAX_TOKEN = 200000;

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

function utility(value: number, scale: number): number {
  return 1 / (1 + value / scale);
}

function evaluateMatrics(result: BenchmarkResult): number {
  try {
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
    return 100 * (
      0.49 * utility(m.average_response_time!, 10) +
      0.23 * utility(m.p95_response_time!, 20) +
      0.23 * utility(m.p99_response_time!, 20) +
      0.05 * utility(m.algorithm_execution_time!, 0.02)
    );
  } catch (error) {
    console.error(`Failed to evaluate metrics: ${error}`);
    return -Infinity;
  }
}

function getLessThanMaxTokenHistory(history: string[], maxTokens: number): any[] {
  let tokenCount = 0;
  const result: string[] = [];
  const filteredHistory = history.map((h) => {
    return h.slice(0, maxTokens/20);
  });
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
  targetTechlonogy: string,
  historySimplified: string[]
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
    history.push(`${getCurrentTimestamp()} Agent > Add Current Questions: ${currentQuestions.join("\n")}`);
    historySimplified.push(`${getCurrentTimestamp()} Agent > Add Current Questions ${currentQuestions.join("\n")}`)
    await fs.mkdir(`${agentFilePath}/${depth}`, { recursive: true });
    await tryWriteFile(`${agentFilePath}/${depth}/problems.json`, JSON.stringify(currentQuestions, null, 2));
    return {
      history,
      currentQuestions,
      historySimplified,
    };
  } catch (error) {
    console.error(`Failed to parse response: ${q1ResponseString}`);
    return {
      history, 
      currentQuestions: [],
      historySimplified,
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
  targetTechlonogy: string,
  historySimplified: string[],
  currentVariables: string[]
) {
  // Handle action B
  console.log("Selected B : Get Current Improvements")
  const q2Prompt = `Reason: ${reason}
Instruction: ${instruction}
problems : ${currentQuestions.join("\n")}
Improvement Principles:\n${principlesArray.join("\n")}
Current Variables:\n${currentVariables.join("\n")}
History:\n${JSON.stringify(getLessThanMaxTokenHistory(history, MAX_TOKEN))}`;
  const q2ResponseString = await openAIClient.getResponse(
    q2Prompt,
    GET_IMPROVEMENT_PROMPT(targetTechlonogy),
    false,
    1,
    "gpt-6.2-astra"
  );
  try {
    const currentImprovements = JSON.parse(q2ResponseString);
    history.push(`${getCurrentTimestamp()} Agent > Add Current Improvements: ${currentImprovements.map((q: any) => `## problem: ${q.problem}
## improvement: ${q.improvement}
## reason: ${q.reason}`).join("\n")}`);
    historySimplified.push(`${getCurrentTimestamp()} Agent > Add Current Improvements ${currentImprovements.map((q: any) => `## problem: ${q.problem}
## improvement: ${q.improvement}`).join("\n")}`)
    await fs.mkdir(`${agentFilePath}/${depth}`, { recursive: true });
    await tryWriteFile(`${agentFilePath}/${depth}/improvements.json`, JSON.stringify(currentImprovements, null, 2));
    return {
      history,
      currentImprovements,
      historySimplified
    };
  } catch (error) {
    console.error(`Failed to parse response: ${q2ResponseString}`);
    return {
      history,
      currentImprovements: [],
      historySimplified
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
  currentSolution: any,
  historySimplified: string[],
  currentVariables: string[],
) {
  // Handle action C
  console.log("Selected C : Get Solution");
  const prevSolution = currentSolution;
  const prevBenchmark = JSON.parse(benchmarkString);
  const prevEvaluationScore = evaluateMatrics(prevBenchmark);
  const q3Prompt = `Reason: ${reason}
Instruction: ${instruction}
abstract: ${abstractText}
benchmark: ${benchmarkString}
Improvements:\n${currentImprovements.map((q) => `## problem: ${q.problem}
## improvement: ${q.improvement}
## reason: ${q.reason}`).join("\n")}
Current Parameters:\n${currentVariables.join("\n")}
History:\n${JSON.stringify(getLessThanMaxTokenHistory(history, MAX_TOKEN))}
Failures:\n${currentFailures.join("\n")}`;
  // special care to generate valid and high-quality solutions
  const q3ResponseString = await openAIClient.getResponse(
    q3Prompt,
    GET_SOLUTION_PROMPT(targetTechlonogy),
    false,
    1,
    "gpt-6.2-astra",
    "high"
  );
  try {
    const q3Response = JSON.parse(q3ResponseString);
    if (!Array.isArray(q3Response) || q3Response.length === 0) {
      throw new Error("Invalid Q3 response");
    }
    historySimplified.push(`${getCurrentTimestamp()} Agent > Candidates ${q3Response.map((item) => `${item?.name} : ${item?.solution}`).join("\n")}`)
    let maxIndex = -1;
    let maxScore = -Infinity;
    const scoreResults = await Promise.all(q3Response.map(async(item: any, index: number) => {
      if (!item.name || !item.solution || !item.expectedBenefit || !item.tradeoffs || !item.improvement || !item.problem) {
        return { index, score: -Infinity };
      }
        try {
        const candidateTitle = item.name;

        const candidateText =
          "## solution\n" + item.solution +
          "\n## benefits\n" + item.expectedBenefit +
          "\n## tradeoffs\n" + item.tradeoffs;
        const result = await choiceD(
        [...history],
        agentFilePath,
        depth,
        reason,
        instruction,
        candidateTitle,
        candidateText,
        "not provided, since it is AI generated new algorithm...",
        currentFailures,
        pythonBenchmark,
        benchmarkString,
        benchmarkStringOriginal ?? "",
        pythonCode,
        currentQuestions,
        item.problem,
        index + 1,
        undefined,
        undefined,
        historySimplified
        );
        const score = result.evaluationScore;
        history.push(`${getCurrentTimestamp()} Agent > Evaluation score for ${candidateTitle} is ${score}(-Infinity if failed, 100 if perfect)`);
        historySimplified.push(`${getCurrentTimestamp()} Agent > Evaluation score for ${candidateTitle} is ${score}(-Infinity if failed, 100 if perfect)`);
        console.log(`Score for index ${index}: ${score}`);
        const fixedResult = {
          pythonCode,
          pythonBenchmark,
          history,
          benchmarkString,
          currentFailures,
          currentQuestions,
          evaluationScore: score,
        }
        return { index, score, result: fixedResult };
      } catch (error) {
        console.error(`Error processing item at index ${index}:`, error);
        return { index, score: -Infinity };
      }
    }));
    const best = scoreResults.reduce((a, b) =>
        a.score >= b.score ? a : b
    );
    if (!Number.isFinite(best.score)) {
      throw new Error("No valid candidates");
    }
    let winner = best.result;
    if (!winner) {
      throw new Error("No valid winner found");
    }
    for (const { index, score } of scoreResults) {
      if (score > maxScore) {
        maxScore = score;
        maxIndex = index;
      }
    }
    if (maxIndex === -1) {
      throw new Error("No valid solution candidates. All candidates evaluation score is -Infinity.");
    }
    let resultIndex = maxIndex;
    let bestResult = q3Response[resultIndex];
    if (prevSolution && best.score < prevEvaluationScore) {
      console.warn(`Best score ${best.score} is less than previous evaluation score ${prevEvaluationScore}`);
      winner = {
        pythonCode,
        pythonBenchmark,
        benchmarkString,
        history,
        currentQuestions,
        currentFailures,
        evaluationScore:prevEvaluationScore,
      };
      bestResult = prevSolution;
      resultIndex = -1;
      maxScore = prevEvaluationScore;
    }
    currentSolution = winner;
    pythonCode = winner.pythonCode;
    pythonBenchmark = winner.pythonBenchmark;
    benchmarkString = winner.benchmarkString;
    console.log(`Selected solution index: ${resultIndex} : ${bestResult.name} with score: ${maxScore}`);
    history.push(`${getCurrentTimestamp()} Agent > Current Solution: ${bestResult.name} | ${bestResult.solution} ${bestResult.expectedBenefit} ${bestResult.tradeoffs} ${bestResult.improvement} with score : ${maxScore}`);
    historySimplified.push(`${getCurrentTimestamp()} Agent > Selected solution index: ${resultIndex} : ${bestResult.name} | ${bestResult.solution} with score: ${maxScore}`);
    solutionCandidates = q3Response
      .filter((_: any, index: number) => index !== resultIndex);
    currentQuestion = bestResult.problem;
    currentImprovement = bestResult.improvement;
    currentImprovements = currentImprovements.filter(
      q => !(
        q.problem === currentQuestion &&
        q.improvement === currentImprovement
      )
    );
    abstractTitle = bestResult.name;
    abstractText = "## solution\n" + bestResult.solution + "\n## benefits\n" + bestResult.expectedBenefit + "\n## tradeoffs\n" + bestResult.tradeoffs;
    doiText = "not provided, since it is AI generated new algorithm...";
    await fs.mkdir(`${agentFilePath}/${depth}`, { recursive: true });
    await tryWriteFile(`${agentFilePath}/${depth}/solution.json`, JSON.stringify(bestResult));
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
        currentImprovement,
        pythonCode,
        pythonBenchmark,
        benchmarkString,
        currentSolution: bestResult,
        historySimplified,
      }; // Skip failure filtering if there are no current failures
    }
    const q3_failiurePrompt = `solution: ${JSON.stringify(bestResult)}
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
      currentImprovement,
      pythonCode,
      pythonBenchmark,
      benchmarkString,
      currentSolution: bestResult,
      historySimplified,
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
      history: history,
      pythonCode: pythonCode,
      pythonBenchmark: pythonBenchmark,
      benchmarkString: benchmarkString,
      currentSolution: null,
      historySimplified: historySimplified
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
  noNeedToSave?: number,
  prevAbstractText?: string,
  prevAbstractTitle?: string,
  historySimplified?: string[]
) {
  // Handle action D
  console.log("Selected D : Get Sample Code And Benchmark");
  const prevPythonCode = pythonCode;
  const prevPythonBenchmark = pythonBenchmark;
  const prevBenchmarkString = benchmarkString;
  let prevEvaluationScore = -Infinity;
  try {
    const prevBenchmark = JSON.parse(prevBenchmarkString);
    prevEvaluationScore = evaluateMatrics(prevBenchmark as any);
  } catch (error) {
    console.error(`Failed to parse previous benchmark: ${error}`);
  }
  const q4Prompt = `Reason: ${reason}
Instruction: ${instruction}
abstract : ${abstractTitle}/${abstractText}
doi : ${doiText}
failures : ${currentFailures.join("\n")}`;
  const q4ResponseString = await openAIClient.getResponse(q4Prompt, GET_SAMPLE_CODE_FROM_ARTICLE_PROMPT(targetTechlonogy), false);
  if (!noNeedToSave) history.push(`${getCurrentTimestamp()} Agent > Python Sample Code for ${abstractTitle}: ${q4ResponseString}`);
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
      evaluationScore: -Infinity,
      abstractTitle: abstractTitle,
      abstractText: abstractText,
      historySimplified: historySimplified
    };
  }
  const q4_2Prompt = `Reason: ${reason}
Instruction: ${instruction}
algorithm : ${q4ResponseString}
Python benchmark: ${pythonBenchmark}
scenario : ${benchmarkString}
failures : ${currentFailures.join("\n")}`;
  let q4_2ResponseString = await openAIClient.getResponse(q4_2Prompt, GET_BENCHMARK_FROM_CODE_PROMPT(targetTechlonogy), false);
//   if (q4_2ResponseString === "null" && benchmarkStringOriginal && benchmarkString === benchmarkStringOriginal) {
//     q4_2ResponseString = benchmarkStringOriginal;
//   }
  let evaluationScore = -Infinity;
  if (!noNeedToSave) history.push(`${getCurrentTimestamp()} Agent > Generated new benchmark: ${q4_2ResponseString}`);
  try {
    await tryWriteFile(`${pyfilePath}/benchmark.py`, q4_2ResponseString);
    let currentBenchmarkString = benchmarkString;
    let currentEvaluationScore = -Infinity;
    if (
      q4_2ResponseString &&
      q4_2ResponseString.trim() !== "null"
    ) {
      console.log("Executing benchmark... @ " + `${pyfilePath}/benchmark.py`)
      const r = await runPython(`${pyfilePath}/benchmark.py`);
      currentEvaluationScore = evaluateMatrics(r as any);
      await fs.writeFile(`${pyfilePath}/result.json`, JSON.stringify(r), { flag: 'w' });
      currentBenchmarkString = JSON.stringify(r);
      evaluationScore = evaluateMatrics(r as any);
      console.log(`Evaluation score for ${abstractTitle} is ${evaluationScore} (-Infinity if failed, 100 if perfect)`);
    } else {
      console.warn("Benchmark response is null or empty.");
      // benchmarkString = JSON.stringify({
      //   error: "Benchmark generation failed"
      // });
      history.push(`${getCurrentTimestamp()} Agent > Benchmark response is null or empty.`);
    }
    if (noNeedToSave || currentEvaluationScore > prevEvaluationScore) {
      console.log(`New benchmark is better than previous. Updating benchmark and code.`);
      benchmarkString = currentBenchmarkString;
      pythonBenchmark = q4_2ResponseString;
      pythonCode = q4ResponseString;
    } else {
      benchmarkString = prevBenchmarkString;
      pythonBenchmark = prevPythonBenchmark;
      pythonCode = prevPythonCode;
      abstractTitle = prevAbstractTitle ?? "no available title";
      abstractText = prevAbstractText ?? "no available abstract";
    }
    if (currentFailures.length > 0) {
      // filter failure
      const q3_failiurePrompt = `Reason: ${reason}
Instruction: ${instruction}
python: ${pythonCode}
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
    // benchmarkString = JSON.stringify({ error: `${error}` });
    if (!noNeedToSave) history.push(`${getCurrentTimestamp()} Agent > Failed to run or write benchmark file: ${error}`);
    return {
      pythonCode: pythonCode,
      pythonBenchmark: pythonBenchmark,
      history: history,
      benchmarkString: benchmarkString,
      currentFailures: currentFailures,
      currentQuestions: currentQuestions,
      evaluationScore: -Infinity,
      abstractTitle: abstractTitle,
      abstractText: abstractText,
      historySimplified: historySimplified,
    };
  }
  currentQuestions = currentQuestions.filter((q) => q !== currentQuestion);
  if (!noNeedToSave) history.push(`${getCurrentTimestamp()} Agent > Benchmark Result for ${abstractTitle}: ${benchmarkString}`);
  return {
    pythonCode: pythonCode,
    pythonBenchmark: pythonBenchmark,
    history: history,
    benchmarkString: benchmarkString,
    currentFailures: currentFailures,
    currentQuestions: currentQuestions,
    evaluationScore: evaluationScore,
    abstractTitle: abstractTitle,
    abstractText: abstractText,
    historySimplified: historySimplified,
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
  currentFailures: string[],
  historySimplified: string[],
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
  history.push(`${getCurrentTimestamp()} Agent > Fail Analysis for ${abstractTitle}: ${q5ResponseString}`);
  try {
    await fs.mkdir(`${agentFilePath}/${depth}`, { recursive: true });
    await tryWriteFile(`${agentFilePath}/${depth}/failure.json`, q5ResponseString);
    const failureData = JSON.parse(q5ResponseString);
    if (!Array.isArray(failureData) || failureData.length === 0 || failureData.some(f => typeof f !== "object")) {
      throw new Error("Failure data is not an array");
    }
    historySimplified.push(`${getCurrentTimestamp()} Agent > Fail Analysis for ${abstractTitle} is ${failureData.map(f => f.failure).join("\n")}`);
    const newFailures = failureData.map(f => `failure: ${f.failure}\ncause: ${f.cause}\ntype: ${f.type}\nevidence: ${f.evidence}\nconfidence: ${f.confidence}\ninsight: ${f.insight}`);
    currentFailures = newFailures;
  } catch(error) {
    console.error("Failed to write failure file: " + error);
  }
  return {
    history: history,
    currentFailures: currentFailures,
    historySimplified: historySimplified,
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
  currentFailures: string[],
  abstractTitle: string,
  historySimplified: string[],
  currentVariables: string[],
) {
  // Handle action E
  console.log("Selected F : Generate new benchmark")
  const q6Prompt = `Reason: ${reason}
Instruction: ${instruction}
algorithm : ${pythonCode}
benchmark: ${pythonBenchmark}
scenario : ${benchmarkString}
failures : ${currentFailures.join("\n")}
current parameters: ${currentVariables.join("\n")}`;
  const q6ResponseString = await openAIClient.getResponse(q6Prompt, GET_BENCHMARK_FROM_CODE_PROMPT(targetTechlonogy), false);
  pythonBenchmark = q6ResponseString;
  history.push(`${getCurrentTimestamp()} Agent > Generated new benchmark: ${q6ResponseString}`);
  historySimplified.push(`${getCurrentTimestamp()} Agent > Generated new benchmark`);
  try {
    await tryWriteFile(`${agentFilePath}/${depth}/benchmark.py`, q6ResponseString);
    if (
        q6ResponseString &&
        q6ResponseString.trim() !== "" &&
        q6ResponseString.trim() !== "null"
    ) {
      console.log("Executing benchmark... @ " + `${agentFilePath}/${depth}/benchmark.py`)
      const r = await runPython(`${agentFilePath}/${depth}/benchmark.py`);
      await fs.writeFile(`${agentFilePath}/${depth}/result.json`, JSON.stringify(r), { flag: 'w' });
      benchmarkString = JSON.stringify(r);
      const evaluationScore = evaluateMatrics(r as any);
      console.log(`Evaluation score for ${abstractTitle} is ${evaluationScore} (-Infinity if failed, 100 if perfect)`);
      history.push(`${getCurrentTimestamp()} Agent > Evaluation score for ${abstractTitle} is ${evaluationScore} (-Infinity if failed, 100 if perfect)`);
      historySimplified.push(`${getCurrentTimestamp()} Agent > Evaluation score for ${abstractTitle} is ${evaluationScore} (-Infinity if failed, 100 if perfect)`);
    }
    if (currentFailures.length === 0) {
      console.log("No current failures to filter."); 
      return {
        history,
        currentFailures,
        benchmarkString,
        pythonBenchmark,
        historySimplified,
      };
    }
    // filter failure
    const q3_failiurePrompt = `python: ${pythonCode}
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
    // benchmarkString = JSON.stringify({ error: `${error}` });
    history.push(`${getCurrentTimestamp()} Agent > Failed to run or write benchmark code : ${error}`);
    return {
      history,
      currentFailures,
      benchmarkString,
      pythonBenchmark,
      historySimplified,
    };
  }
  return {
    history,
    currentFailures,
    benchmarkString,
    pythonBenchmark,
    historySimplified,
  };
}
async function choiceG(
  history: string[],
  agentFilePath: string,
  depth: number,
  reason: string,
  instruction: string,
  targetTechlonogy: string,
  historySimplified: string[]
) {
  // Implement the logic for choice A here
  // Handle action A
  console.log("Selected G : Get Current Variables")
  const q1Prompt = `Reason: ${reason}
Instruction: ${instruction}
History:\n${JSON.stringify(getLessThanMaxTokenHistory(history, MAX_TOKEN))}`;
  const q1ResponseString = await openAIClient.getResponse(q1Prompt, GENERATE_VARIABLES_PROMPT(targetTechlonogy), true);
  try {
    const currentVariables = JSON.parse(q1ResponseString);
    history.push(`${getCurrentTimestamp()} Agent > Add Current Variables: ${currentVariables.join("\n")}`);
    historySimplified.push(`${getCurrentTimestamp()} Agent > Add Current Variables ${currentVariables.join("\n")}`)
    await fs.mkdir(`${agentFilePath}/${depth}`, { recursive: true });
    await tryWriteFile(`${agentFilePath}/${depth}/variables.json`, JSON.stringify(currentVariables, null, 2));
    return {
      history,
      currentVariables,
      historySimplified,
    };
  } catch (e) {
    console.error(`Failed to generate variables: ${e}`);
    return {
      history,
      currentVariables: [],
      historySimplified,
    }
  }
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
  let rootIdeaEvaluationScore: number = -Infinity;
  try {
    const benchmark = JSON.parse(benchmarkString);
    rootIdeaEvaluationScore = evaluateMatrics(benchmark);
  } catch (error) {
    console.error(`Failed to parse benchmark JSON: ${error}`);
    rootIdeaEvaluationScore = -100; 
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
  let historySimplified: string[] = [];
  let currentQuestions: string[] = [];
  let currentQuestion: string = "";
  let currentImprovements: any[] = [];
  let currentImprovement: string = "";
  let currentFailures: string[] = [];
  let solutionCandidates: any[] = [];
  let currentSolution: any | null = null;
  let currentVariables: string[] = [];
  let pythonCode: string = await tryReadFile(`${filePath}/python/sample.py`) ?? "not provided ...";
  let pythonBenchmark: string = await tryReadFile(`${filePath}/benchmark/benchmark_burst.py`) ?? "not provided ...";
  const agentFilePath = `${filePath}/${Date.now()}/agent`;
  await fs.mkdir(agentFilePath, { recursive: true });
  console.log("Init History...")
  history.push(`${getCurrentTimestamp()} User > Title : ${abstractTitle}`);
  history.push(`${getCurrentTimestamp()} User > Abstract : ${abstractText}`);
  history.push(`${getCurrentTimestamp()} User > Benchmark Content : ${benchmarkString}`);
  historySimplified.push("Start AI Loop");
  historySimplified.push(`${getCurrentTimestamp()} User > Title : ${abstractTitle} | ${rootIdeaEvaluationScore}`);
  console.log("Start Orchestration Loop");
  // TODO : Add Finish Tool
  while(depth < MAX_DEPTH) {
    console.log(`Depth: ${depth}`);
    await fs.mkdir(`${agentFilePath}/${depth}`, { recursive: true });
    const prompt = `[Selection History]: ${historyOnlySelection.join("->")}
[currentProblems]: ${currentQuestions.join("\n")}
[currentProblem]: ${currentQuestion}
[parameters]: ${currentVariables.join("\n")}
[currentImprovementCandidates]: ${currentImprovements.map((q) => `## problem: ${q.problem}
## improvement: ${q.improvement}
## reason: ${q.reason}`).join("\n")}
[currentImprovement]: ${currentImprovement}
[failures] : ${currentFailures.join("\n")}
[History]\n\n${JSON.stringify(getLessThanMaxTokenHistory(history, MAX_TOKEN))}`
    const response1String = await openAIClient.getResponse(prompt, SINGLE_TREE_ORCHESTRATION_PROMPT(targetTechlonogy), false);
    const response1 = JSON.parse(response1String);
    if (!response1 || !response1.action || !VALID_ACTIONS.includes(response1.action)) {
      console.error(`Invalid response: ${response1String}`);
      return;
    }
    const reason = response1.reason ?? "";
    const instruction = response1.instruction ?? "";
    history.push(`${getCurrentTimestamp()} Agent > Depth ${depth} Action: ${response1.action} With Reason: ${reason}`);
    historyOnlySelection.push(response1.action);
    historySimplified.push(`${getCurrentTimestamp()} Agent > Depth ${depth} Action: ${response1.action} With Reason: ${reason.slice(0, 100)}...`);
    switch(response1.action) {
      case "A":
        // Handle action A
        const {history: h1, currentQuestions: cq1, historySimplified: hs1} = await choiceA(
          history,
          agentFilePath,
          depth, reason,
          instruction,
          abstractText,
          doiText,
          targetTechlonogy,
          historySimplified
        );
        history = h1;
        currentQuestions = cq1;
        historySimplified = hs1;
        break;
      case "B":
        // Handle action B
        const {history: h2, currentImprovements: ci2, historySimplified: hs2} = await choiceB(
          history,
          agentFilePath,
          depth,
          reason,
          instruction,
          currentQuestions,
          principlesArray,
          targetTechlonogy,
          historySimplified,
          currentVariables
        );
        history = h2;
        currentImprovements = ci2;
        historySimplified = hs2;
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
          currentImprovement: ci3,
          pythonCode: pc3,
          pythonBenchmark: pb3,
          benchmarkString: bs3,
          currentSolution: cs3,
          historySimplified: hs3,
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
          currentQuestions,
          currentSolution,
          historySimplified,
          currentVariables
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
        pythonCode = pc3;
        pythonBenchmark = pb3;
        benchmarkString = bs3;
        currentSolution = cs3;
        historySimplified = hs3;
        break;
      case "D":
        const {
          pythonCode: pc4,
          pythonBenchmark: pb4,
          history: h4,
          benchmarkString: bs4,
          currentFailures: cf4,
          currentQuestions: cq4,
          evaluationScore: ev4,
          abstractTitle: ati4,
          abstractText: ate4,
          historySimplified: hs4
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
          undefined,
          abstractText,
          abstractTitle,
          historySimplified
        );
        pythonCode = pc4;
        pythonBenchmark = pb4;
        history = h4;
        benchmarkString = bs4;
        currentFailures = cf4;
        currentQuestions = cq4;
        abstractTitle = ati4;
        abstractText = ate4;
        historySimplified = hs4 ?? [];
        history.push(`${getCurrentTimestamp()} Agent > Evaluation score for ${abstractTitle} is ${ev4}(-Infinity if failed, 100 if perfect)`);
        historySimplified.push(`${getCurrentTimestamp()} Agent > Evaluation score for ${abstractTitle} is ${ev4}(-Infinity if failed, 100 if perfect)`);
        break;
      case "E":
        const {
          history: h5,
          currentFailures: cf5,
          historySimplified: hs5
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
          currentFailures,
          historySimplified
        );
        history = h5;
        currentFailures = cf5;
        historySimplified = hs5;
        break;
      case "F":
        const {
          history: h6,
          currentFailures: cf6,
          benchmarkString: bs6,
          pythonBenchmark: pb6,
          historySimplified: hs6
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
          currentFailures,
          abstractTitle,
          historySimplified,
          currentVariables
        );
        history = h6;
        currentFailures = cf6;
        benchmarkString = bs6;
        pythonBenchmark = pb6;
        historySimplified = hs6;
        break;
      case "G":
        const {
          history: h7,
          currentVariables: cv7,
          historySimplified: hs7
        } = await choiceG(
          history,
          agentFilePath,
          depth,
          reason,
          instruction,
          targetTechlonogy,
          historySimplified
        );
        history = h7;
        currentVariables = cv7;
        historySimplified = hs7;
        break;
      default:
        console.error(`Unhandled action: ${response1.action}`);
        return;
    }
    await tryWriteFile(`${agentFilePath}/${depth}/history.json`, JSON.stringify(history, null, 2));
    await tryWriteFile(`${agentFilePath}/${depth}/history_simplified.json`, JSON.stringify(historySimplified, null, 2));
    depth++;
  }
  await tryWriteFile(`${agentFilePath}/history.json`, JSON.stringify(history, null, 2));
  await tryWriteFile(`${agentFilePath}/history_simplified.json`, JSON.stringify(historySimplified, null, 2));
  await fs.mkdir(`${agentFilePath}/python`, { recursive: true });
  await fs.mkdir(`${agentFilePath}/benchmark`, { recursive: true });
  await tryWriteFile(`${agentFilePath}/python/sample.py`, pythonCode);
  await tryWriteFile(`${agentFilePath}/benchmark/benchmark.py`, pythonBenchmark);
  await tryWriteFile(`${agentFilePath}/benchmark/result.json`, benchmarkString);
}

const targetTechlonogy = "Round Robin, load balancing";
// 10.1109_smartcloud55982.2022.00044
// 10.1109_icaace61206.2024.10549453 -> enable to improve solution
// 10.1088_1742-6596_2404_1_012047 -> difficult to improve solution
// 10.1155_2016_3896065
// 10.3745_jips.2013.9.3.379 -> enable to improve solution
// 10.48084_etasr.12773 -> difficult to simulate original algorithm
// 10.21742_apjcri.2016.09.01 -> enable to improve solution
// 10.5281_zenodo.15479273 -> difficult to improve solution
const doi = "10.1109_icaace61206.2024.10549453";
main(targetTechlonogy, doi);