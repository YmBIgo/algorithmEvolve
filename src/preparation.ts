import fs from "fs/promises";
import { fetchSearchPapers } from "./api/scite.js";
import { openAIClient } from "./llm/openai.js";
import { GET_BENCHMARK_FROM_CODE_PROMPT, GET_SAMPLE_CODE_FROM_ARTICLE_PROMPT, JUDGE_WHETHER_ARTICLE_CONTAINS_TARGET_TECHNOLOGY_PROMPT } from "./prompt/article.js";
import { tryReadFile, tryWriteFile } from "./utils/files.js";
import { runPython } from "./utils/process.js";
import { getOpenAlexPaperInformation } from "./api/openAlex.js";

async function preparation(q: string) {
  console.log("Step1 : Get new target technology:", q);
  const spaceRemovedQ = q.replace(/\s+/g, "_");
  const filePath = `./data/${spaceRemovedQ}`;
  try {
    await fs.mkdir(filePath, { recursive: true });
  } catch (error) {
    console.error("Error creating directory:", error);
    return;
  }
  console.log("Step2 : Searching articles...")
  const articles = await fetchSearchPapers(q, 100 /** 20〜50にしたい */);
  const threeSplittedArticles: (typeof articles)[] = [];
  for (let i = 0; i < articles.length; i += 10) {
    threeSplittedArticles.push(articles.slice(i, i + 10));
  }
  const resultArticles = (
    await Promise.all(
      threeSplittedArticles.map(async (as) => {
        const chunkResults: (typeof articles[number])[] = [];
        for (const article of as) {
          let abstract = article.fulltextExcerpts.length
            ? article.fulltextExcerpts.join(" ")
            : article.abstract ?? null;
          const doi = article.doi ?? null;
          if (!abstract && !doi && !article.title) {
            console.log(`No abstract or DOI available for article: ${article.title}`);
            return;
          }
          if (!abstract && doi) {
            const openAlexResponse = await getOpenAlexPaperInformation(article.doi, true);
            if (!openAlexResponse || !openAlexResponse.abstract) {
              console.log(`No OpenAlex abstract found for DOI: ${doi}`);
              return;
            }
            abstract = openAlexResponse.abstract ?? null;
          }
          const prompt = `abstract : ${abstract}\ndoi : ${doi}`;
          const response = await openAIClient.getResponse(
            prompt,
            JUDGE_WHETHER_ARTICLE_CONTAINS_TARGET_TECHNOLOGY_PROMPT(targetTechlonogy),
            true
          );
          if (response.toLowerCase() === "true") {
            chunkResults.push({...article, abstract});
          }
        }
        return chunkResults;
      })
    )
  ).flat().filter(Boolean);
  console.log(resultArticles.map((article) => article.title + ": " + article.doi).join("\n\n"));
  console.log("Step3 : Implement Python sample code for the filtered articles");
  const threeSplittedResultArticles: (typeof resultArticles)[] = [];
  for (let i = 0; i < resultArticles.length; i += 3) {
    threeSplittedResultArticles.push(resultArticles.slice(i, i + 3));
  }
  await Promise.all(
    threeSplittedResultArticles.map(async (as) => {
      for (const article of as) {
        // Implement Python sample code for each article here
        // You can use openAIClient.getResponse() to generate the code if needed
        console.log("Generating sample code for article:", article.doi);
        const doiFolderPath = `${filePath}/${article.doi.replace(/\//g, "_")}`;
        await fs.mkdir(doiFolderPath, { recursive: true });
        await tryWriteFile(`${filePath}/${article.doi.replace(/\//g, "_")}/abstract.json`, JSON.stringify(article, null, 2));
        const abstract = article.fulltextExcerpts.length
          ? article.fulltextExcerpts.join(" ")
          : article.abstract ?? "abstract not provided...";
        const doi = article.doi ?? "DOI not provided";
        const prompt = `abstract : ${abstract}\ndoi : ${doi}`;
        const response = await openAIClient.getResponse(
          prompt,
          GET_SAMPLE_CODE_FROM_ARTICLE_PROMPT(targetTechlonogy),
          true
        );
        console.log(`Generated sample code for article: ${article.doi}`);
        if (response === "null" || !response.includes("class LoadBalancer:")) {
          console.log(`Article ${article.doi} is identical to the standard implementation. Skipping.`);
          continue;
        }
        try {
          const pythonFolderPath = `${filePath}/${article.doi.replace(/\//g, "_")}/python`;
          await fs.mkdir(pythonFolderPath, { recursive: true });
          await tryWriteFile(`${pythonFolderPath}/sample.py`, response);
          console.log(`Saved sample code for article: ${article.doi}`);
          console.log("Step4 : Generating benchmark code for article:", article.doi);
          const benchmarkSeedJsonPaths = [
            `${filePath}/test_sample/high_load.json`,
            `${filePath}/test_sample/heterogeneous_servers.json`,
            `${filePath}/test_sample/burst_traffic.json`
          ];
          await Promise.all(
            benchmarkSeedJsonPaths.map(async (jsonPath, index) => {
              try {
                const scenarioString = await tryReadFile(jsonPath) ?? "{}";
                const scenario = JSON.parse(scenarioString);
                const prompt = `algorithm: ${response}\nscenario: ${JSON.stringify(scenario, null, 2)}`;
                const benchmarkCode = await openAIClient.getResponse(
                  prompt,
                  GET_BENCHMARK_FROM_CODE_PROMPT(targetTechlonogy),
                  false
                );
                if (benchmarkCode === "null" || !benchmarkCode.includes("if __name__ == \"__main__\":")) {
                  console.log(`Benchmark code for article ${article.doi} is invalid. Skipping.`);
                  return;
                }
                const title = index === 0 ? "high" : index === 1 ? "heterogeneous" : "burst"
                const benchmarkFolderPath = `${filePath}/${article.doi.replace(/\//g, "_")}/benchmark`;
                await fs.mkdir(benchmarkFolderPath, { recursive: true });
                await tryWriteFile(`${benchmarkFolderPath}/benchmark_${title}.py`, benchmarkCode);
                console.log(`Saved benchmark code for article: ${article.doi}`);
                const r = await runPython(`${benchmarkFolderPath}/benchmark_${title}.py`);
                await tryWriteFile(`${benchmarkFolderPath}/benchmark_result_${title}.json`, JSON.stringify(r, null, 2));
                console.log(`Benchmark result for article: ${article.doi} with scenario ${title}`);
              } catch (error) {
                console.error(`Error generating benchmark for article ${article.doi} with scenario ${jsonPath}:`, error);
              }
            })
          );
        } catch (error) {
          console.error("Error creating directory for article:", error);
          continue;
        }
      }
    })
  );
  console.log(`Step5 : Technological Improvement candidates are at file path ./data/${q}/improvement_candidates/principles.json`)
}

const targetTechlonogy = "Round Robin, load balancing"
preparation(targetTechlonogy);

