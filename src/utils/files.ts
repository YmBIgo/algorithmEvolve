import fs from "fs/promises";

export async function tryReadFile(filePath: string) {
  try {
    const data = await fs.readFile(filePath, "utf-8");
    return data;
  } catch (error) {
    console.error(`Failed to read file at ${filePath}:`, error);
    return null;
  }
}

export async function tryWriteFile(filePath: string, data: string) {
  try {
    await fs.writeFile(filePath, data, "utf-8");
    return true;
  } catch (error) {
    console.error(`Failed to write file at ${filePath}:`, error);
    return false;
  }
}
