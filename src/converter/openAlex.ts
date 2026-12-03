import { convertString } from "../utils/values.js";

export type OpenAlexTree = {
  paper: OpenAlexPaper;
  references: OpenAlexTree[];
}

// example : https://api.openalex.org/works/W2741809807
export type OpenAlexPaper = {
  id: string; // id
  doi: string; // doi
  title: string; // title
  authors: { id: string; name: string }[]; // authorships>author.display_name
  abstract: string; // abstract_inverted_index
  publicationDate: string; // publication_date
  openAccessUrl: string; // open_access.oa_url
  references: string[]; // referenced_works
  type?: string
};

export function constructAbstractionByInvertedIndex(abstractInvertedIndex: Record<string, number[]>): string {
  const abstractArray: string[] = [];
  for (const [word, positions] of Object.entries(abstractInvertedIndex)) {
    for (const position of positions) {
      abstractArray[position] = word;
    }
  }
  return abstractArray.join(" ");
}

export function convertOpenAlexPaper(openAlexPaper: any): OpenAlexPaper {
  return {
    id: convertString(openAlexPaper.id),
    doi: convertString(openAlexPaper.doi),
    title: convertString(openAlexPaper.title),
    authors: openAlexPaper?.authorships?.map((a: any) => convertString(a.author.display_name)) || [],
    abstract: constructAbstractionByInvertedIndex(openAlexPaper?.abstract_inverted_index ?? {}) || convertString(openAlexPaper.abstract) || "",
    publicationDate: convertString(openAlexPaper.publication_date),
    openAccessUrl: convertString(openAlexPaper.open_access?.oa_url || ""),
    references: openAlexPaper?.referenced_works?.map((r: any) => convertString(r)) || [],
    type: convertString(openAlexPaper?.type)
  };
}

export function convertOpenAlexTree(openAlexTree: any): OpenAlexTree {
  return {
    paper: convertOpenAlexPaper(openAlexTree.paper),
    references: openAlexTree.references?.map((r: any) => convertOpenAlexTree(r)) || [],
  };
}