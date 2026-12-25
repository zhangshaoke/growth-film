import { spawn } from 'node:child_process';

/** Runs a tool and collects its output; rejects with the end of stderr on a non-zero exit. */
export const run = (cmd: string, args: string[], input?: Buffer): Promise<{ stdout: Buffer; stderr: string }> =>
  new Promise((resolve, reject) => {
    const child = spawn(cmd, args, { stdio: ['pipe', 'pipe', 'pipe'] });
    const out: Buffer[] = [];
    const err: Buffer[] = [];
    child.stdout.on('data', (d) => out.push(d));
    child.stderr.on('data', (d) => err.push(d));
    child.stdin.on('error', () => {}); // the tool may exit before reading everything
    child.on('error', (e: NodeJS.ErrnoException) =>
      reject(e.code === 'ENOENT' ? new Error(`${cmd} is not installed (brew install ffmpeg)`) : e),
    );
    child.on('close', (code) => {
      const stderr = Buffer.concat(err).toString();
      if (code === 0) resolve({ stdout: Buffer.concat(out), stderr });
      else reject(new Error(`${cmd} exited with ${code}: ${stderr.trim().split('\n').slice(-4).join(' | ')}`));
    });
    child.stdin.end(input);
  });

export const ffmpeg = (args: string[], input?: Buffer) => run('ffmpeg', ['-hide_banner', '-nostdin', '-y', ...args], input);

/** Maps with at most `limit` tasks at a time. */
export const pool = async <T, R>(items: T[], limit: number, fn: (item: T) => Promise<R>): Promise<R[]> => {
  const results = new Array<R>(items.length);
  let next = 0;
  await Promise.all(
    Array.from({ length: Math.min(limit, items.length) }, async () => {
      while (next < items.length) {
        const i = next++;
        results[i] = await fn(items[i]!);
      }
    }),
  );
  return results;
};
