/**
 * 招商 AI 任务轮询（工作台前端约定：间隔 2 秒、最多 90 次）。
 *
 * 与后端 GET /api/sai/tasks/{id} 的契约一致；轮询参数以后端返回的 poll 字段为准，
 * 后端没给时退回这里的默认值（2 s × 90 次）。
 */

export type SaiTaskStatus =
  | 'queued'
  | 'running'
  | 'in_review'
  | 'succeeded'
  | 'failed'
  | 'cancelled';

export interface SaiTaskSnapshot {
  id: string;
  status: SaiTaskStatus;
  progress: number;
  error_code: string | null;
  output_version: number;
  review_level: string | null;
  output?: unknown;
}

export interface SaiPollHint {
  interval_ms: number;
  max_attempts: number;
  timeout_message: string;
}

export const SAI_POLL_INTERVAL_MS = 2000;
export const SAI_POLL_MAX_ATTEMPTS = 90;
export const SAI_POLL_TIMEOUT_MESSAGE = '仍在处理，可稍后在任务列表查看';

/** 轮询可以停下来的状态：人工复核（in_review）也算"处理完"，剩下的是人来点通过。 */
const SETTLED_STATUSES: ReadonlySet<SaiTaskStatus> = new Set<SaiTaskStatus>([
  'in_review',
  'succeeded',
  'failed',
  'cancelled',
]);

export function isSaiTaskSettled(status: SaiTaskStatus): boolean {
  return SETTLED_STATUSES.has(status);
}

export type SaiPollOutcome = 'settled' | 'timeout' | 'aborted' | 'error';

export interface SaiPollResult {
  /** settled=拿到终态；timeout=90 次用完仍在处理；aborted=调用方取消；error=请求异常 */
  outcome: SaiPollOutcome;
  /** 实际发出的请求次数（timeout 时等于 maxAttempts） */
  attempts: number;
  /** 最后一次拿到的任务快照（首次请求就失败时为 null） */
  task: SaiTaskSnapshot | null;
  /** 仅 timeout 时有值 */
  message?: string;
  /** 仅 error 时有值 */
  error?: unknown;
}

export interface PollSaiTaskOptions {
  fetcher: (taskId: string) => Promise<SaiTaskSnapshot>;
  /** 默认 2000 ms */
  intervalMs?: number;
  /** 默认 90 次 */
  maxAttempts?: number;
  /** 注入 sleep，方便单测不真的等 2 秒；默认 setTimeout */
  wait?: (ms: number) => Promise<void>;
  signal?: AbortSignal;
  /** 每次拿到快照回调一次，用于更新进度条 */
  onUpdate?: (task: SaiTaskSnapshot) => void;
}

const defaultWait = (ms: number): Promise<void> =>
  new Promise((resolve) => {
    setTimeout(resolve, ms);
  });

export interface PollConfigOverride {
  intervalMs?: number;
  maxAttempts?: number;
  timeoutMessage?: string;
}

/** 把后端下发的 poll 字段转成轮询参数（缺字段时用默认值兜底）。 */
export function pollConfigFromHint(
  hint: Partial<SaiPollHint> | null | undefined,
  override: PollConfigOverride = {},
): { intervalMs: number; maxAttempts: number; timeoutMessage: string } {
  return {
    intervalMs: override.intervalMs ?? hint?.interval_ms ?? SAI_POLL_INTERVAL_MS,
    maxAttempts: override.maxAttempts ?? hint?.max_attempts ?? SAI_POLL_MAX_ATTEMPTS,
    timeoutMessage: override.timeoutMessage ?? hint?.timeout_message ?? SAI_POLL_TIMEOUT_MESSAGE,
  };
}

/**
 * 轮询直到任务出终态。第 maxAttempts 次请求之后一定停下来，返回 outcome='timeout'
 * 与「仍在处理，可稍后在任务列表查看」，由调用方提示用户去任务列表看。
 */
export async function pollSaiTask(
  taskId: string,
  options: PollSaiTaskOptions,
): Promise<SaiPollResult> {
  const intervalMs = options.intervalMs ?? SAI_POLL_INTERVAL_MS;
  const maxAttempts = Math.max(1, Math.floor(options.maxAttempts ?? SAI_POLL_MAX_ATTEMPTS));
  const wait = options.wait ?? defaultWait;
  const { fetcher, signal, onUpdate } = options;

  let task: SaiTaskSnapshot | null = null;
  let attempts = 0;

  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    if (signal?.aborted) {
      return { outcome: 'aborted', attempts, task };
    }
    try {
      task = await fetcher(taskId);
    } catch (error) {
      if (signal?.aborted) {
        return { outcome: 'aborted', attempts, task };
      }
      return { outcome: 'error', attempts, task, error };
    }
    attempts = attempt;
    onUpdate?.(task);
    if (isSaiTaskSettled(task.status)) {
      return { outcome: 'settled', attempts, task };
    }
    if (attempt < maxAttempts) {
      await wait(intervalMs);
    }
  }

  return {
    outcome: 'timeout',
    attempts,
    task,
    message: SAI_POLL_TIMEOUT_MESSAGE,
  };
}
