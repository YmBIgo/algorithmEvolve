import { convertOpenAlexPaper, type OpenAlexPaper } from "../converter/openAlex.js";
import { sleep } from "../utils/sleep.js";

export const OPENALEX_MAX_RETRY = 3;

// example1 : https://api.openalex.org/works/W2741809807
// example2 : https://api.openalex.org/works/doi:10.52202/075280-0517
export async function getOpenAlexPaperInformation(
  openAlexId: string,
  withDoi: boolean = false,
  retry: number = 1,
): Promise<OpenAlexPaper | null> {
  if (retry > OPENALEX_MAX_RETRY) {
    console.error("Max retry attempts reached for OpenAlex API");
    return null;
  }
  try {
    const id = withDoi ? `doi:${openAlexId}` : openAlexId;
    const endpoint = `https://api.openalex.org/works/${id}`;
    const response = await fetch(endpoint);
    const data = await response.json() as any;
    return convertOpenAlexPaper(data);
  } catch (error) {
    console.error("Error fetching OpenAlex paper information:", retry);
    await sleep(1000); // add a delay before retrying
    return await getOpenAlexPaperInformation(openAlexId, withDoi, retry + 1);
  }
}