import { convertNumber, convertString } from "../utils/values.js";

export type SemanticScholarPaper = {
  paperId: string;
  title: string;
  url?: string;
  year?: number;
  citationCount?: number;
  abstract?: string;
  authors?: string[];
};

export function convertSemanticScholarPaper(data: any): SemanticScholarPaper {
  return {
    paperId: convertString(data.paperId),
    title: convertString(data.title),
    url: convertString(data.url),
    year: convertNumber(data.year),
    citationCount: convertNumber(data.citationCount),
    abstract: convertString(data.abstract),
    authors: data.authors?.map((author: any) => convertString(author.name)) ?? [],
  };
}