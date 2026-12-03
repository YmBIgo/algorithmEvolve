import { convertNumber, convertString } from "../utils/values.js";

export type Depth1Category = {
  keyword: string;
  purpose: string;
  steps: Depth1CategoryStep[];
}

export type Depth1CategoryStep = {
  id: number;
  name: string;
  description: string;
  techniques: string[];
  subSteps?: Depth2CategoryTechnology[];
}

export function convertToDepth1Category(data: any): Depth1Category {
  return {
    keyword: convertString(data.keyword),
    purpose: convertString(data.purpose),
    steps: data.steps?.map((step: any) => ({
      id: convertNumber(step.id),
      name: convertString(step.name),
      description: convertString(step.description),
      techniques: step.techniques?.map((tech: any) => convertString(tech)) ?? [],
    })) ?? [],
  };
}

export type Depth2Category = {
  product: string;
  operation: string;
  technologies: Depth2CategoryTechnology[];
}

export type Depth2CategoryTechnology = {
  name: string;
  description: string;
}

export function convertToDepth2Category(data: any): Depth2Category {
  return {
    product: convertString(data.product),
    operation: convertString(data.operation),
    technologies: data?.techniques?.map((tech: any) => ({
      name: convertString(tech.name),
      description: convertString(tech.description),
    })) || [],
  };
}

export type Depth1Categorize = {
  matches: Depth1CategorizeMatch[];
  new_categories: Depth1CategorizeNewCategory[];
}

export type Depth1CategorizeMatch = {
  step_id: number;
  step_name: string;
  reason: string;
  confidence: number;
}
export type Depth1CategorizeNewCategory = {
  name: string;
  description: string;
  reason: string;
  insert_after_step_id: number | null;
}

export function convertToDepth1Categorize(data: any): Depth1Categorize {
  return {
    matches: data.matches?.map((match: any) => ({
      step_id: convertNumber(match.step_id),
      step_name: convertString(match.step_name),
      reason: convertString(match.reason),
      confidence: convertNumber(match.confidence),
    })) || [],
    new_categories: data?.new_categories?.map((category: any) => ({
      name: convertString(category.name),
      description: convertString(category.description),
      reason: convertString(category.reason),
      insert_after_step_id: category.insert_after_step_id !== null ? convertNumber(category.insert_after_step_id) : null,
    })) || [],
  };
}

export type StructuredTechnologyTree = {
  step_name: string;
  categories: StructuredTechnologyTreeCategory;
}

export type StructuredTechnologyTreeCategory = {
  name: string;
  description: string;
  isOriginalCategory?: boolean;
  children?: StructuredTechnologyTreeCategory[];
}

export function convertToStructuredTechnologyTree(data: any, originalCategoryNames: string[]): StructuredTechnologyTree {
  return {
    step_name: convertString(data.step_name),
    categories: convertToStructuredTechnologyTreeCategory(data.categories, originalCategoryNames),
  }
}

export function convertToStructuredTechnologyTreeCategory(data: any, originalCategoryNames: string[]): StructuredTechnologyTreeCategory {
  return {
    name: convertString(data.name),
    description: convertString(data.description),
    children: data.children?.map((child: any) => convertToStructuredTechnologyTreeCategory(child, originalCategoryNames)) || [],
    isOriginalCategory: originalCategoryNames.includes(convertString(data.name)),
  };
}