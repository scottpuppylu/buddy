// 她用引擎的工具改自己工作資料夾裡的檔之前，先留一份舊的，不用她自己備份（沙盒也不准她寫備份區）。
//   config.folder  她的工作資料夾；別的地方不管（他的檔由 hands 改，那邊自己會留）
//   config.undo    放哪：undo\<時間>\<磁碟>\<原本的路徑>，和 xl_hands._backup 同一種擺法，line_authz.clean_undo 照天數清
// write、edit 知道要動哪個檔，只留那一個。指令列看不出會動哪些，就把整個資料夾裡還沒留過的版本都留一份；同一個版本只留一次。
// 不擋任何工具。留不成的，用工具結果後面的一則附註告訴她是哪個檔、為什麼，同一個版本只講一次。
// 掛鉤的用法照 dsh-claude-style 的 session-rewind.js（MIT）；附註的格式照引擎自己的 repeat-tool-reminder。
import { randomUUID } from 'node:crypto';
import { copyFile, mkdir, readFile, readdir, stat, writeFile } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { basename, dirname, isAbsolute, join, parse, relative, resolve } from 'node:path';

export const name = 'xl-keep-old';
const ONE = new Set(['write', 'edit']);
const SHELL = new Set(['pwsh', 'bash', 'powershell', 'shell', 'run_code']);
const SKIP = new Set(['node_modules', '.git', '.venv', 'venv', '__pycache__']); // 重裝就有的，不是她寫的

const two = (n) => String(n).padStart(2, '0');
const stamp = (at) =>
  `${at.getFullYear()}${two(at.getMonth() + 1)}${two(at.getDate())}-${two(at.getHours())}${two(at.getMinutes())}${two(at.getSeconds())}`;

export function apply(ctx, config) {
  const { folder, undo } = config;
  const maxFile = config.maxFile ?? 50 * 1024 * 1024;
  const maxAll = config.maxAll ?? 300 * 1024 * 1024;
  const maxCount = config.maxCount ?? 3000;
  const listFile = join(undo, 'workspace-kept.json');
  let kept; // 檔案 → { v: 哪個版本, at: 留在哪 }
  const said = new Set(); // 講過留不成的
  const notes = new Map(); // callId → 要跟她說的
  let line = Promise.resolve(); // 一次一個，兩個工具同時叫也不會互相踩

  const inside = (path) => {
    const rest = relative(folder, path);
    return rest !== '' && !rest.startsWith('..') && !isAbsolute(rest);
  };
  const version = (info) => `${Math.trunc(info.mtimeMs)}:${info.size}`;

  async function files(dir, out) {
    for (const one of await readdir(dir, { withFileTypes: true })) {
      if (out.length >= maxCount) return out;
      const path = join(dir, one.name);
      if (one.isDirectory()) {
        if (!SKIP.has(one.name)) await files(path, out); // 連到別處的捷徑不是資料夾也不是檔案，不會跟進去
      } else if (one.isFile()) out.push(path);
    }
    return out;
  }

  async function keep(paths, at, all) {
    const missed = [];
    let total = 0;
    let wrote = false;
    for (const path of paths) {
      let info;
      try {
        info = await stat(path);
      } catch (error) {
        if (error.code !== 'ENOENT') missed.push([path, 'x', `讀不到：${error.code ?? error.name}`]);
        continue; // 新的檔：沒有舊的可以留
      }
      if (!info.isFile()) continue;
      const key = path.toLowerCase();
      const v = version(info);
      if (kept[key]?.v === v && existsSync(kept[key].at)) continue;
      if (info.size > maxFile || (all && total + info.size > maxAll)) {
        missed.push([path, v, '太大']);
        continue;
      }
      const { root } = parse(path);
      let to;
      for (let late = 0; to === undefined || existsSync(to); late++) // 同一秒內改兩次：各留各的，不蓋掉前一份
        to = join(undo, stamp(new Date(at.getTime() + late * 1000)), root.replace(/[:\\/]+$/, '').replaceAll('\\', '_'), path.slice(root.length));
      try {
        await mkdir(dirname(to), { recursive: true });
        await copyFile(path, to);
        if ((await stat(to)).size !== info.size) throw Object.assign(new Error(), { code: '大小不一樣' });
        kept[key] = { v, at: to };
        total += info.size;
        wrote = true;
      } catch (error) {
        missed.push([path, v, `複製不成：${error.code ?? error.name}`]);
      }
    }
    if (wrote) {
      for (const key of Object.keys(kept)) if (!existsSync(kept[key].at)) delete kept[key]; // 過期清掉的
      await writeFile(listFile, JSON.stringify(kept)).catch(() => {}); // 記不住就下次再留一次
    }
    return missed;
  }

  async function before(exec) {
    kept ??= JSON.parse(await readFile(listFile, 'utf8').catch(() => '{}'));
    const args = exec.arguments ?? {};
    const one = ONE.has(exec.name);
    let paths;
    let missed = [];
    if (one) {
      const path = resolve(folder, String(args.file_path ?? args.path ?? ''));
      if (!inside(path)) return;
      paths = [path];
    } else {
      paths = await files(folder, []);
      if (paths.length >= maxCount) missed.push([folder, 'many', `檔案太多，只看了前 ${maxCount} 個`]);
    }
    missed = [...missed, ...(await keep(paths, new Date(), !one))];
    const fresh = missed.filter(([path, v, why]) => !said.has(`${path}|${v}|${why}`));
    if (fresh.length === 0) return;
    for (const [path, v, why] of fresh) said.add(`${path}|${v}|${why}`);
    const list = fresh.slice(0, 5).map(([path, , why]) => `${basename(path)}（${why}）`).join('、');
    notes.set(exec.callId, `（系統訊息，不是他說的話：這一步動手之前，這幾個沒能先留一份舊的：${list}${fresh.length > 5 ? `，還有 ${fresh.length - 5} 個` : ''}。改掉就找不回原本的。）`);
  }

  ctx.on('tools/pre-execute', async (exec, next) => {
    const tool = String(exec?.name ?? '').split('__').pop().toLowerCase();
    if (ONE.has(tool) || SHELL.has(tool)) {
      line = line.then(() => before({ name: tool, arguments: exec.arguments, callId: exec.callId })).catch((error) => {
        kept ??= {};
        const why = error.code ?? error.name;
        if (said.has(why)) return;
        said.add(why);
        notes.set(exec.callId, `（系統訊息，不是他說的話：這一步動手之前，沒能先留一份舊的（${why}）。改掉就找不回原本的。）`);
      });
      await line;
    }
    return next();
  });
  ctx.on('tools/post-execute', async (exec, _result, next) => {
    const decision = await next();
    const text = notes.get(exec?.callId);
    if (text === undefined) return decision;
    notes.delete(exec.callId);
    const note = { id: randomUUID(), role: 'user', content: [{ type: 'text', text }], source: { kind: 'xl-keep-old', form: 'notice', summary: 'no old copy' } };
    return { ...decision, additionalContexts: [note, ...(decision.additionalContexts ?? [])] };
  });
}
