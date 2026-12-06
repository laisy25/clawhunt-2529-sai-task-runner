import { describe, expect, it, vi } from 'vitest';

import {
  SAI_POLL_INTERVAL_MS,
  SAI_POLL_MAX_ATTEMPTS,
  SAI_POLL_TIMEOUT_MESSAGE,
  pollConfigFromHint,
  pollSaiTask,
  type SaiTaskSnapshot,
} from './pollSaiTask';

const running = (progress = 10): SaiTaskSnapshot => ({
  id: 'task-1',
  status: 'running',
  progress,
  error_code: null,
  output_version: 0,
  review_level: 'auto',
});

const done = (): SaiTaskSnapshot => ({
  id: 'task-1',
  status: 'succeeded',
  progress: 100,
  error_code: null,
  output_version: 1,
  review_level: 'auto',
  output: { score: 82 },
});

const noSleep = () => Promise.resolve();

describe('pollSaiTask 轮询约定', () => {
  it('默认参数就是 2 秒 × 90 次', () => {
    expect(SAI_POLL_INTERVAL_MS).toBe(2000);
    expect(SAI_POLL_MAX_ATTEMPTS).toBe(90);
    expect(SAI_POLL_TIMEOUT_MESSAGE).toBe('仍在处理，可稍后在任务列表查看');
  });

  it('第 90 次后停止轮询并返回超时结果', async () => {
    const fetcher = vi.fn(async () => running());
    const waits: number[] = [];

    const result = await pollSaiTask('task-1', {
      fetcher,
      wait: async (ms) => {
        waits.push(ms);
      },
    });

    expect(fetcher).toHaveBeenCalledTimes(90);
    expect(result.outcome).toBe('timeout');
    expect(result.attempts).toBe(90);
    expect(result.message).toBe('仍在处理，可稍后在任务列表查看');
    expect(result.task?.status).toBe('running');
    // 最后一次请求之后不再 sleep
    expect(waits).toHaveLength(89);
    expect(new Set(waits)).toEqual(new Set([2000]));
  });

  it('边界：第 89 次仍在轮询、第 90 次才返回超时', async () => {
    const statuses: number[] = [];
    const fetcher = vi.fn(async () => {
      statuses.push(fetcher.mock.calls.length);
      return running();
    });
    const result = await pollSaiTask('task-1', { fetcher, wait: noSleep });

    expect(result.outcome).toBe('timeout');
    // 第 89 次请求时任务仍非终态，所以还会再发第 90 次
    expect(statuses).toHaveLength(90);
    expect(statuses[88]).toBe(89);
    expect(statuses[89]).toBe(90);
    expect(result.attempts).toBe(90);
  });

  it('maxAttempts=2 时正好两次请求、一次等待', async () => {
    const waits: number[] = [];
    const fetcher = vi.fn(async () => running());
    const result = await pollSaiTask('task-1', {
      fetcher,
      maxAttempts: 2,
      wait: async (ms) => {
        waits.push(ms);
      },
    });
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(waits).toEqual([SAI_POLL_INTERVAL_MS]);
    expect(result.outcome).toBe('timeout');
  });

  it('任务中途出终态就立刻停，不会跑满 90 次', async () => {
    const sequence = [running(5), running(45), done()];
    const fetcher = vi.fn(async () => sequence[Math.min(fetcher.mock.calls.length - 1, sequence.length - 1)]);

    const result = await pollSaiTask('task-1', { fetcher, wait: noSleep });

    expect(result.outcome).toBe('settled');
    expect(result.attempts).toBe(3);
    expect(fetcher).toHaveBeenCalledTimes(3);
    expect(result.task?.status).toBe('succeeded');
    expect(result.task?.output_version).toBe(1);
  });

  it('人工复核（in_review）也算处理结束', async () => {
    const fetcher = vi.fn(async (): Promise<SaiTaskSnapshot> => ({
      ...running(100),
      status: 'in_review',
      review_level: 'human',
    }));
    const result = await pollSaiTask('task-1', { fetcher, wait: noSleep });
    expect(result.outcome).toBe('settled');
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it('failed 会带回 error_code，由界面展示', async () => {
    const fetcher = vi.fn(async (): Promise<SaiTaskSnapshot> => ({
      ...running(0),
      status: 'failed',
      error_code: 'TIMEOUT',
    }));
    const result = await pollSaiTask('task-1', { fetcher, wait: noSleep });
    expect(result.outcome).toBe('settled');
    expect(result.task?.error_code).toBe('TIMEOUT');
  });

  it('可以按后端下发的 poll 字段轮询', async () => {
    const { intervalMs, maxAttempts, timeoutMessage } = pollConfigFromHint({
      interval_ms: 1500,
      max_attempts: 3,
      timeout_message: '稍后再看',
    });
    expect([intervalMs, maxAttempts, timeoutMessage]).toEqual([1500, 3, '稍后再看']);

    const fetcher = vi.fn(async () => running());
    const result = await pollSaiTask('task-1', { fetcher, intervalMs, maxAttempts, wait: noSleep });
    expect(fetcher).toHaveBeenCalledTimes(3);
    expect(result.outcome).toBe('timeout');
  });

  it('请求异常时返回 error，不会无限重试', async () => {
    const fetcher = vi.fn(async () => {
      throw new Error('network down');
    });
    const result = await pollSaiTask('task-1', { fetcher, wait: noSleep });
    expect(result.outcome).toBe('error');
    expect(result.attempts).toBe(0);
    expect((result.error as Error).message).toBe('network down');
  });

  it('外部取消（AbortSignal）时停下', async () => {
    const controller = new AbortController();
    const fetcher = vi.fn(async () => {
      controller.abort();
      return running();
    });
    const result = await pollSaiTask('task-1', { fetcher, wait: noSleep, signal: controller.signal });
    expect(result.outcome).toBe('aborted');
    expect(result.attempts).toBe(1);
  });

  it('每次拿到的进度都会回调给界面', async () => {
    const seen: number[] = [];
    const sequence = [running(10), running(60), done()];
    const fetcher = vi.fn(async () => sequence[Math.min(fetcher.mock.calls.length - 1, 2)]);
    await pollSaiTask('task-1', {
      fetcher,
      wait: noSleep,
      onUpdate: (task) => seen.push(task.progress),
    });
    expect(seen).toEqual([10, 60, 100]);
  });
});
