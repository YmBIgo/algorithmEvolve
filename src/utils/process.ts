import { spawn } from "child_process";

export const runPython = (scriptPath: string, args: string[] = []) => {
  return new Promise((resolve, reject) => {
    const python = spawn("python3", [scriptPath, ...args]);

    let stdout = "";
    let stderr = "";

    python.stdout.setEncoding("utf8");
    python.stderr.setEncoding("utf8");

    python.stdout.on("data", (data) => {
      stdout += data;
    });

    python.stderr.on("data", (data) => {
      stderr += data;
    });

    python.on("error", reject);

    python.on("close", (code) => {
      if (code !== 0) {
        return reject(
          new Error(stderr || `Exit code: ${code}`)
        );
      }

      try {
        console.log(stdout.slice(0, 100) + "...");
        resolve(JSON.parse(stdout));
      } catch (error) {
        reject(error);
      }
    });
  });
};