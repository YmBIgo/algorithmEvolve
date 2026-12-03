import { convertNumber, convertString } from "../utils/values.js";
import type { OpenAlexPaper } from "./openAlex.js";

export type ScitePaper = {
  id: string;
  title: string;
  abstract?: string;
  authors?: {id: string; name: string;}[];
  publicationDate?: number;
  doi?: string;
  openAccessUrl?: string;
  references?: string[];
}

export function convertScitePaper(data: any): OpenAlexPaper {
  return {
    id: convertString(data.id),
    title: convertString(data.title),
    abstract: convertString(data.abstract),
    authors: Array.isArray(data.authors) ? data.authors.map((a: any) => {
      return {
        id: convertString(a.authorID),
        name: convertString(a.authorName)
      };
    }) : undefined,
    publicationDate: convertString(data.year),
    doi: convertString(data.doi),
    openAccessUrl: "",
    references: [],
    type: convertString(data.normalizedTypes[0] ?? "unknown")
  };
}

export type SciteCitation = {
  id: string;
  type: string; // supporting | contradicting | mentioning | unclassified
  typeConfidence: number;
  target: string; // doi id
  section: string; // introduction | methods | results | discussion | other
  positive: number;
  negative: number;
  neutral: number;
}

export function convertSciteCitation(data: any): SciteCitation {
  return {
    id: convertString(data.id),
    type: convertString(data.type),
    typeConfidence: convertNumber(data.typeConfidence),
    target: convertString(data.target),
    section: convertString(data.section),
    positive: convertNumber(data.positive),
    negative: convertNumber(data.negative),
    neutral: convertNumber(data.neutral),
  };
}

export type SciteSearchPatent = {
  id: string;
  slug: string;
  familyId: string;
  languages: string[];
  abstract?: { value?: string };
  byLanguage?: any;
  title?: string;
  categories?: { name: string }[];
  inventors?: { unformattedName: string }[];
  filingStatus?: { name: string };
}