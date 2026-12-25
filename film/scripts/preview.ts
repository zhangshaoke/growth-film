import { spawn } from 'node:child_process';
import { writeFile } from 'node:fs/promises';
import path from 'node:path';
import { parseArgs } from 'node:util';
import { StoryboardError, prepare } from './prepare.ts';

const main = async () => {
  const { values } = parseArgs({
    args: process.argv.slice(2).filter((a) => a !== '--'),
    options: { storyboard: { type: 'string' }, port: { type: 'string' }, 'no-open': { type: 'boolean', default: false } },
  });
  if (!values.storyboard) throw new StoryboardError('Usage: pnpm preview --storyboard <path> [--port <n>] [--no-open]');
  const prepared = await prepare(values.storyboard);
  const propsFile = path.join(prepared.workDir, 'props.json');
  await writeFile(propsFile, JSON.stringify(prepared.props));
  const film = path.resolve(import.meta.dirname, '..');
  const args = ['--import', path.join(film, 'scripts/localhost-only.mjs'), path.join(film, 'node_modules/@remotion/cli/remotion-cli.js'), 'studio', 'src/index.ts', `--props=${propsFile}`, '--disable-ask-ai'];
  if (values.port) args.push(`--port=${values.port}`);
  if (values['no-open']) args.push('--no-open');
  const studio = spawn(process.execPath, args, { cwd: film, stdio: 'inherit' });
  for (const signal of ['SIGINT', 'SIGTERM'] as const) process.on(signal, () => studio.kill(signal));
  const code = await new Promise<number>((resolve) => studio.on('close', (c) => resolve(c ?? 0)));
  await prepared.close();
  return code;
};

main().then(
  (code) => process.exit(code),
  (e) => {
    console.error(e instanceof StoryboardError ? e.message : e);
    process.exit(1);
  },
);
