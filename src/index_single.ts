import fs from "fs/promises";
import { openAIClient } from "./llm/openai.js";
import { FAIL_ANALYSIS_PROMPT, GET_IMPROVEMENT_PROMPT, GET_PROBLEM_PROMPT, GET_SOLUTION_PROMPT, SELECT_SOLUTION_PROMPT, SINGLE_ORCHESTRATION_PROMPT } from "./prompt/agent.js";
import { GET_BENCHMARK_FROM_CODE_PROMPT, GET_SAMPLE_CODE_FROM_ARTICLE_PROMPT } from "./prompt/article.js";
import { tryReadFile, tryWriteFile } from "./utils/files.js";
import { runPython } from "./utils/process.js";

const VALID_ACTIONS = ["A", "B", "C", "D", "E", "F"];
const MAX_DEPTH = 15;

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
  let currentQuestions: string[] = [];
  let currentQuestion: string = "";
  let currentImprovements: any[] = [];
  let currentImprovement: string = "";
  let currentFailures: string[] = [];
  let pythonCode: string = await tryReadFile(`${filePath}/python/sample.py`) ?? "not provided ...";
  const agentFilePath = `${filePath}/agent`;
  console.log("Init History...")
  history.push(`User > Title : ${abstractTitle}`);
  history.push(`User > Abstract : ${abstractText}`);
  history.push(`User > Benchmark Content : ${benchmarkString}`);
  console.log("Start Orchestration Loop");
  while(depth < MAX_DEPTH) {
    console.log(`Depth: ${depth}`);
    const prompt = `[History]\n\n${history.join("\n")}
failures : ${currentFailures.join("\n")}`
    const response1String = await openAIClient.getResponse(prompt, SINGLE_ORCHESTRATION_PROMPT(targetTechlonogy), false);
    const response1 = JSON.parse(response1String);
    if (!response1 || !response1.action || !VALID_ACTIONS.includes(response1.action)) {
      console.error(`Invalid response: ${response1String}`);
      return;
    }
    history.push(`Agent > Action: ${response1.action}`);
    switch(response1.action) {
      case "A":
        // Handle action A
        console.log("Selected A : Get Current Questions")
        const q1Prompt = `abstract: ${abstractText}\ndoi: ${doiText}\nHistory:\n${history.join("\n")}`;
        const q1ResponseString = await openAIClient.getResponse(q1Prompt, GET_PROBLEM_PROMPT(targetTechlonogy), true);
        try {
          currentQuestions = JSON.parse(q1ResponseString);
          history.push(`Agent > Add Current Questions: ${currentQuestions.join("\n")}`);
          await fs.mkdir(`${agentFilePath}/${depth}`, { recursive: true });
          await tryWriteFile(`${agentFilePath}/${depth}/problems.json`, JSON.stringify(currentQuestions, null, 2));
        } catch (error) {
          console.error(`Failed to parse response: ${q1ResponseString}`);
          break;
        }
        break;
      case "B":
        // Handle action B
        console.log("Selected B : Get Current Improvements")
        const q2Prompt = `problems : ${currentQuestions.join("\n")}\nImprovement Principles:\n${principlesArray.join("\n")}\nHistory:\n${history.join("\n")}`;
        const q2ResponseString = await openAIClient.getResponse(q2Prompt, GET_IMPROVEMENT_PROMPT(targetTechlonogy), false);
        try {
          currentImprovements = JSON.parse(q2ResponseString);
          history.push(`Agent > Add Current Improvements: ${currentImprovements.map((imp: any) => `solve ${imp.problem} for ${imp.improvement}`).join("\n")}`);
          await fs.mkdir(`${agentFilePath}/${depth}`, { recursive: true });
          await tryWriteFile(`${agentFilePath}/${depth}/improvements.json`, JSON.stringify(currentImprovements, null, 2));
        } catch (error) {
          console.error(`Failed to parse response: ${q2ResponseString}`);
          break;
        }
        break;
      case "C":
        // Handle action C
        console.log("Selected C : Get Solution")
        const q3Prompt = `abstract: ${abstractText}\nbenchmark: ${benchmarkString}\nImprovements:\n${currentImprovements.map((imp: any) => `solve ${imp.problem} for ${imp.improvement}`).join("\n")}\nHistory:\n${history.join("\n")}\nFailures:\n${currentFailures.join("\n")}`;
        const q3ResponseString = await openAIClient.getResponse(q3Prompt, GET_SOLUTION_PROMPT(targetTechlonogy), false);
        try {
          const q3Response = JSON.parse(q3ResponseString);
          const q3_2Prompt = q3ResponseString
          const q3_2ResponseString = await openAIClient.getResponse(q3_2Prompt, SELECT_SOLUTION_PROMPT(targetTechlonogy), false);
          const _resultIndex = parseInt(q3_2ResponseString);
          const resultIndex = isNaN(_resultIndex) ? -1 : _resultIndex;
          history.push(`Agent > Add Q3 Response: ${JSON.stringify(q3Response[resultIndex])}`);
          abstractTitle = q3Response[resultIndex].name;
          abstractText = "## solution\n" + q3Response[resultIndex].solution + "\n## benefits\n" + q3Response[resultIndex].expectedBenefit + "\n## tradeoffs\n" + q3Response[resultIndex].tradeoffs;
          currentImprovement = q3Response[resultIndex].improvement;
          currentQuestion = q3Response[resultIndex].problem;
          doiText = "not provided, since it is AI generated new algorithm...";
          await fs.mkdir(`${agentFilePath}/${depth}`, { recursive: true });
          await tryWriteFile(`${agentFilePath}/${depth}/solution.json`, JSON.stringify(q3Response[resultIndex]));
        } catch (error) {
          console.error(`Failed to parse response: ${q3ResponseString}`);
          break;
        }
        break;
      case "D":
        // Handle action D
        console.log("Selected D : Get Sample Code And Benchmark")
        const q4Prompt = `abstract : ${abstractTitle}/${abstractText}\ndoi : ${doiText}\nfailures : ${currentFailures.join("\n")}`;
        const q4ResponseString = await openAIClient.getResponse(q4Prompt, GET_SAMPLE_CODE_FROM_ARTICLE_PROMPT(targetTechlonogy), false);
        pythonCode = q4ResponseString;
        history.push(`Agent > Python Sample Code for ${abstractTitle}: ${q4ResponseString}`);
        try {
          await fs.mkdir(`${agentFilePath}/${depth}`, { recursive: true });
          await tryWriteFile(`${agentFilePath}/${depth}/sample.py`, q4ResponseString);
        } catch (error) {
          console.error(`Failed to create agent directory: ${error}`);
          break;
        }
        const q4_2Prompt = `algorithm : ${q4ResponseString}
scenario : ${benchmarkString}
failures : ${currentFailures.join("\n")}`;
        let q4_2ResponseString = await openAIClient.getResponse(q4_2Prompt, GET_BENCHMARK_FROM_CODE_PROMPT(targetTechlonogy), false);
        if (q4_2ResponseString === "null" && benchmarkStringOriginal && benchmarkString === benchmarkStringOriginal) {
          q4_2ResponseString = benchmarkStringOriginal;
        }
        try {
          await tryWriteFile(`${agentFilePath}/${depth}/benchmark.py`, q4_2ResponseString);
        } catch (error) {
          console.error(`Failed to write benchmark file: ${error}`);
          break;
        }
        if (!q4_2ResponseString || q4_2ResponseString !== "null") {
          console.log("Executing benchmark... @ " + `${agentFilePath}/${depth}/benchmark.py`)
          const r = await runPython(`${agentFilePath}/${depth}/benchmark.py`);
          await fs.writeFile(`${agentFilePath}/${depth}/result.json`, JSON.stringify(r), { flag: 'w' });
          benchmarkString = JSON.stringify(r);
        }
        currentQuestions = currentQuestions.filter((q) => q !== currentQuestion);
        currentQuestion = "Not provided...";
        history.push(`Agent > Benchmark Result for ${abstractTitle}: ${benchmarkString}`);
        break;
      case "E":
        // Handle action E
        console.log("Selected E : Fail Analysis")
        const q5Prompt = `abstract: ${abstractTitle}/${abstractText}
current problems: ${currentQuestions.join("\n")}
current improvement: ${currentImprovement}
Python code: ${pythonCode}
Benchmark: ${benchmarkString}
History:\n${history.join("\n")}`;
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
        break;
      case "F":
        const q6Prompt = `algorithm : ${pythonCode}
scenario : ${benchmarkString}
failures : ${currentFailures.join("\n")}`;
        const q6ResponseString = await openAIClient.getResponse(q6Prompt, GET_BENCHMARK_FROM_CODE_PROMPT(targetTechlonogy), false);
        try {
          await tryWriteFile(`${agentFilePath}/${depth}/benchmark.py`, q6ResponseString);
        } catch (error) {
          console.error(`Failed to write benchmark file: ${error}`);
          break;
        }
        if (!q6ResponseString || q6ResponseString !== "null") {
          console.log("Executing benchmark... @ " + `${agentFilePath}/${depth}/benchmark.py`)
          const r = await runPython(`${agentFilePath}/${depth}/benchmark.py`);
          await fs.writeFile(`${agentFilePath}/${depth}/result.json`, JSON.stringify(r), { flag: 'w' });
          benchmarkString = JSON.stringify(r);
        }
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
const doi = "10.1109_icaace61206.2024.10549453";
main(targetTechlonogy, doi);