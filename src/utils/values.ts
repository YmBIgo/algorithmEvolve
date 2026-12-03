export function convertString(value: any): string {
  return String(value ?? "");
}

export function convertNumber(value: any): number {
  return isNaN(Number(value)) ? -1 : Number(value);
}

export function convertBoolean(value: any): boolean {
  return Boolean(value);
}