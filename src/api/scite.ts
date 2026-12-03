import type { OpenAlexPaper } from "../converter/openAlex.js";
import { convertSciteCitation, convertScitePaper, type SciteCitation, type SciteSearchPatent } from "../converter/scite.js";
import { sleep } from "../utils/sleep.js";

export const SCITE_API_BASE_URL = "https://api.scite.ai";
export const SCITE_MAX_RETRY = 3;

export async function fetchScitePaper(
  id: string,
  retry: number = 1,
): Promise<OpenAlexPaper | null> {
  if (!id) {
    console.error("Invalid paper ID");
    return null;
  }
  if (retry > SCITE_MAX_RETRY) {
    console.error("Max retry attempts reached for Scite API");
    return null;
  }
  try {
  const response = await fetch(`${SCITE_API_BASE_URL}/papers/${id}`);
  const data = await response.json() as any;
//   const paperChild = Object.keys(data.papers)[0];
//   console.log("Paper child ID:", paperChild);
//   const papers = data.papers[`${paperChild}`];
  const converted = convertScitePaper(data);
  return converted;
  } catch (error) {
    console.error("Error fetching Scite paper information:", retry);
    return await fetchScitePaper(id, retry + 1);
  }
}

export async function fetchSciteReferences(
  id: string,
  retry: number = 1
): Promise<SciteCitation[]> {
  if (retry > SCITE_MAX_RETRY) {
    console.error("Max retry attempts reached for Scite API");
    return [];
  }
  try {
    const response = await fetch(`${SCITE_API_BASE_URL}/api_partner/references/references_from/${id}`,
      {
        method: "GET",
        headers: {
            "Content-Type": "application/json",
            "Authorization": `Bearer ${process.env.SCITE_API_KEY2}`
        }
      }
    );
    const data = await response.json() as any;
    if (!Array.isArray(data.references)) {
      throw new Error("Invalid response format");
    }
    const converted = data.references.map((r: any) => {
      return convertSciteCitation({
        ...r,
        type: "not provided",
        typeConfidence: 0,
        positive: 0,
        negative: 0,
        neutral: 0,
      });
    });
    return converted;
  } catch (error) {
    console.error("Error fetching Scite references:", retry);
    return await fetchSciteReferences(id, retry + 1);
  }
}

export async function fetchSearchPapers(
  query: string,
  page: number = 10,
  retry: number = 1
): Promise<any[]> { // Replace `any` with the appropriate type
  if (retry > SCITE_MAX_RETRY) {
    console.error("Max retry attempts reached for Scite API");
    return [];
  }
  try {
    const url = new URL(`${SCITE_API_BASE_URL}/api_partner/search`);
    url.searchParams.set("title", query);
    url.searchParams.set("limit", page.toString());

    const response = await fetch(url,
      {
        method: "GET",
        headers: {
            "Content-Type": "application/json",
            "Authorization": `Bearer ${process.env.SCITE_API_KEY2}`
        }
      }
    );
    const data = await response.json() as any;
    const result = data.hits ?? [];
    return result;
  } catch (error) {
    console.error("Error fetching Scite search papers:", retry);
    return await fetchSearchPapers(query, page, retry + 1);
  }
}

export async function fetchSciteCitation(
  id: string,
  retry: number = 1,
): Promise<SciteCitation[]> {
  if (retry > SCITE_MAX_RETRY) {
    console.error("Max retry attempts reached for OpenAlex API");
    return [];
  }
  try {
    // cited_by 参照している論文
    // citing 参照されている論文
    const response = await fetch(`${SCITE_API_BASE_URL}/api_partner/citations/cited_by/${id}`,
      {
        method: "GET",
        headers: {
            "Content-Type": "application/json",
            "Authorization": `Bearer ${process.env.SCITE_API_KEY2}`
        }
      }
    );
    const data = await response.json() as any;
    if (!Array.isArray(data.citations)) {
      throw new Error("Invalid response format");
    }
    const converted = data.citations.map(convertSciteCitation);
    if (converted.length === 0) {
      console.warn("No Scite citations found for paper ID:", id);
      return await fetchSciteReferences(id);
    }
    return converted;
  } catch (error) {
    console.error("Error fetching Scite citations:", retry);
    return await fetchSciteCitation(id, retry + 1);
  }
}

export async function fetchScitePatentsSearch(
  query: string,
  page: number = 1,
  retry: number = 1
): Promise<SciteSearchPatent[]> {
  if (retry > SCITE_MAX_RETRY) {
    console.error("Max retry attempts reached for Scite API");
    return [];
  }
  try {
    const url = new URL(`${SCITE_API_BASE_URL}/api_partner/evidence/patents`);
    url.searchParams.set("q", query);
    url.searchParams.set("p", page.toString());
    const response = await fetch(url,
      {
        method: "GET",
        headers: {
            "Content-Type": "application/json",
            "Authorization": `Bearer ${process.env.SCITE_API_KEY2}`
        }
      }
    );
    const data = await response.json() as any;
    const result1 = data.results ?? [];
    const result2 = result1.map((item: any) => {
      const patents = item.patents;
      return patents.map((patent: any) => ({
        slug: patent.slug,
        familyId: patent.familyId,
        languages: patent.languages?.map((lang: any) => lang.id) ?? [],
        title: patent.title?.name || "",
        abstract:{
        value : patent.abstract ||
          patent.byLanguage?.ja?.abstract ||
          patent.byLanguage?.en?.abstract ||
          patent.byLanguage?.zh?.abstract ||
          patent.byLanguage?.ko?.abstract ||
          patent.byLanguage?.de?.abstract ||
          patent.byLanguage?.fr?.abstract || ""
        },
        byLanguage: patent.byLanguage || {},
        id: patent.id || "",
        filingStatus: {
          name: patent.filingStatus?.name || "-"
        },
        inventors: patent.inventors?.map((i: any) => ({
          unformattedName: i.name.name || ""
        })) || [],
        categories: patent.categories?.map((c: any) => ({ name: c?.name })).filter(Boolean) || [],
        applicants: patent.applicants?.map((a: any) => ({ name: a.normalizedName || "" })).filter(Boolean) || [],
        assignees: patent.assignees?.map((a: any) => ({ name: a.name?.name || a.normalizedName || "" })).filter(Boolean) || []
      }));
    }).flat();
    return result2;
  } catch (error) {
    console.error("Error fetching Scite patents search:", retry);
    return await fetchScitePatentsSearch(query, page, retry + 1);
  }
}

export async function fetchScitePatent(
  slug: string,
  retry: number = 1
): Promise<any | null> {
  if (retry > SCITE_MAX_RETRY) {
    console.error("Max retry attempts reached for Scite API");
    return null;
  }
  try {
    const url = new URL(`${SCITE_API_BASE_URL}/api_partner/evidence/patents/${slug}`);
    const response = await fetch(url,
      {
        method: "GET",
        headers: {
            "Content-Type": "application/json",
            "Authorization": `Bearer ${process.env.SCITE_API_KEY2}`
        }
      }
    );
    const data = await response.json() as any;
    if (!data) {
      throw new Error("Invalid response format");
    }
    const patent = data;
    if (!patent) {
      throw new Error("Patent not found");
    }
    await sleep(500); // wait for 1 second before retrying
    return patent;
  } catch (error) {
    console.error("Error fetching Scite patent:", retry);
    return await fetchScitePatent(slug, retry + 1);
  }
}