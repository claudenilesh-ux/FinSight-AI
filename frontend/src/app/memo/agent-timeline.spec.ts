// Tests for the bars of a multi-agent review.

import { AgentRunDetail, AgentTask } from '../api/cases-api';
import { timelineBars } from './agent-timeline';

// One agent that worked between two seconds of the same minute. No end means it still works.
function task(agent: string, from: number, to: number | null, execution = 1): AgentTask {
  const time = (second: number) => new Date(Date.UTC(2026, 11, 22, 10, 0, second)).toISOString();
  return {
    agent,
    label: agent,
    execution,
    status: to === null ? 'running' : 'completed',
    started_at: time(from),
    finished_at: to === null ? null : time(to),
  } as AgentTask;
}

function run(status: AgentRunDetail['status'], agents: AgentTask[]) {
  return { status, agents, steps: [] } as unknown as AgentRunDetail;
}

it('puts agents that worked at the same time above each other', () => {
  const bars = timelineBars(
    run('completed', [task('first', 0, 5), task('second', 0, 5), task('writer', 5, 10)]),
  );
  expect(bars.map((bar) => [bar.left, bar.width, bar.time])).toEqual([
    [0, 50, '5.0 s'],
    [0, 50, '5.0 s'],
    [50, 50, '5.0 s'],
  ]);
});

it('draws a working agent to the end of the line, without a time', () => {
  const [done, working] = timelineBars(
    run('running', [task('first', 0, 4), task('second', 4, null)]),
  );
  expect(done.left + done.width).toBeLessThan(100);
  expect(working.left + working.width).toBe(100);
  expect(working.time).toBe('');
});

it('names later rounds, and has no bars before the first agent starts', () => {
  const [, again] = timelineBars(run('completed', [task('critic', 0, 1), task('critic', 1, 2, 2)]));
  expect(again.label).toBe('critic · attempt 2');
  expect(again.key).toBe('critic/2');
  expect(timelineBars(run('queued', []))).toEqual([]);
});
