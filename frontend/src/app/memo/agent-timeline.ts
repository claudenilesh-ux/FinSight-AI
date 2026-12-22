// The picture of a multi-agent review: one bar per agent, from its start to its end.
// Bars above each other show which agents worked at the same time. The same times are in
// the "Agents" table as numbers, so screen readers skip this picture.

import { Component, computed, input } from '@angular/core';
import { AgentRunDetail, AgentTask } from '../api/cases-api';

// One bar, ready to draw. left and width are percentages of the whole line.
interface Bar {
  key: string;
  label: string;
  status: AgentTask['status'];
  left: number;
  width: number;
  /** How long the agent worked, such as '9.9 s'. Empty while it works. */
  time: string;
}

// The latest time we know of in this run, in milliseconds.
function lastKnownTime(run: AgentRunDetail): number {
  let last = 0;
  for (const task of run.agents) {
    last = Math.max(last, Date.parse(task.finished_at ?? task.started_at));
  }
  for (const step of run.steps) {
    last = Math.max(last, Date.parse(step.created_at));
  }
  return last;
}

// Turns the agents of a run into bars.
export function timelineBars(run: AgentRunDetail): Bar[] {
  if (run.agents.length === 0) {
    return [];
  }
  let start = Date.parse(run.agents[0].started_at);
  for (const task of run.agents) {
    start = Math.min(start, Date.parse(task.started_at));
  }
  // At least one second, so a very quick run never divides by zero.
  let total = Math.max(1000, lastKnownTime(run) - start);
  // While agents work, leave some space on the right: more is still coming.
  if (run.status === 'running') {
    total = total * 1.25;
  }

  const bars: Bar[] = [];
  for (const task of run.agents) {
    const from = Date.parse(task.started_at) - start;
    const left = (from / total) * 100;
    // A working agent's bar goes to the end of the line.
    let width = 100 - left;
    let time = '';
    if (task.finished_at !== null) {
      const worked = Date.parse(task.finished_at) - Date.parse(task.started_at);
      width = (worked / total) * 100;
      time = `${(worked / 1000).toFixed(1)} s`;
    }
    let label = task.label;
    if (task.execution > 1) {
      label = `${task.label} · attempt ${task.execution}`;
    }
    bars.push({
      key: `${task.agent}/${task.execution}`,
      label: label,
      status: task.status,
      left: left,
      width: width,
      time: time,
    });
  }
  return bars;
}

@Component({
  selector: 'app-agent-timeline',
  styleUrl: './agent-timeline.css',
  templateUrl: './agent-timeline.html',
})
export class AgentTimeline {
  readonly run = input.required<AgentRunDetail>();
  protected readonly bars = computed(() => timelineBars(this.run()));
}
