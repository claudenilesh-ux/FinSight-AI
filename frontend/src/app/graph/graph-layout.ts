// Turns a case's knowledge graph (spec 13b) into a picture of four columns:
// ratios, figures, where they were found, and files. Plain functions, no screen and no API.
//
// Nothing is calculated from the amounts here. They are only written as text.

import { formatNumber } from '@angular/common';
import { CaseGraph, FigureNode, GraphNode, RatioNode } from '../api/cases-api';
import { limitText, titleOf, valueText } from '../results/ratio-text';

// One box of the picture.
export interface GraphBox {
  id: string;
  node: GraphNode;
  name: string;
  /** The second text: a value, an amount or a page. '' when there is none. */
  detail: string;
  /** A state in words, such as 'Needs review'. '' when there is none. */
  state: string;
  tone: 'ok' | 'review' | 'quiet';
}

export interface GraphColumn {
  title: string;
  boxes: GraphBox[];
  /** The height in rem that one box of this column needs. */
  slot: number;
}

// One link, always written from the ratios' side to the files' side.
export interface GraphLink {
  from: string;
  to: string;
}

// One line between two columns. "gap" 0 lies between the first and the second column.
export interface GraphLine extends GraphLink {
  gap: number;
  fromY: number;
  toY: number;
}

/** '880000' and 'AED' become 'AED 880,000.00', as in the Figures table. */
export function amountText(figure: FigureNode) {
  if (figure.amount === null) {
    return '';
  }
  const amount = formatNumber(Number(figure.amount), 'en-US', '1.2-2');
  return `${figure.currency ?? ''} ${amount}`.trim();
}

function figureBox(figure: FigureNode): GraphBox {
  const box: GraphBox = {
    id: figure.id,
    node: figure,
    name: titleOf(figure.name),
    detail: amountText(figure),
    state: '',
    tone: 'quiet',
  };
  if (figure.status === 'missing') {
    box.state = 'Missing';
    box.tone = 'review';
  } else if (figure.status === 'unclear') {
    box.state = 'Unclear';
    box.tone = 'review';
  } else if (figure.entered_by_analyst) {
    box.state = 'By hand';
  }
  return box;
}

function ratioBox(ratio: RatioNode): GraphBox {
  const box: GraphBox = {
    id: ratio.id,
    node: ratio,
    name: titleOf(ratio.name),
    detail: '',
    state: '',
    tone: 'quiet',
  };
  if (ratio.value === null) {
    box.state = 'Not calculated';
    return box;
  }
  box.detail = valueText(ratio.value, ratio);
  // null means that there is no limit, so there is nothing to say.
  if (ratio.needs_review === true) {
    box.state = 'Needs review';
    box.tone = 'review';
  } else if (ratio.needs_review === false) {
    box.state = 'Within limit';
    box.tone = 'ok';
  }
  return box;
}

/** The limit of a ratio in words, or null when it has none or is another kind of node. */
export function limitOf(node: GraphNode) {
  if (node.kind !== 'ratio') {
    return null;
  }
  return limitText(node);
}

/** The links that are drawn. Every link points towards the files. */
export function linksOf(graph: CaseGraph): GraphLink[] {
  const links: GraphLink[] = [];
  for (const edge of graph.edges) {
    if (edge.kind === 'has_document') {
      continue; // Every file belongs to the open case, so this says nothing new.
    }
    if (edge.kind === 'has_page') {
      // The API writes file → page. The picture runs the other way.
      links.push({ from: edge.target, to: edge.source });
    } else {
      links.push({ from: edge.source, to: edge.target });
    }
  }
  return links;
}

// Figures in the order in which the ratios use them, so fewer lines cross.
// Figures that no ratio uses come last.
function sortFigures(graph: CaseGraph, figures: GraphBox[]): GraphBox[] {
  const boxes = new Map<string, GraphBox>();
  for (const figure of figures) {
    boxes.set(figure.id, figure);
  }
  // A Set keeps the order of adding, and a figure that is added again stays in its place.
  const sorted = new Set<GraphBox>();
  for (const edge of graph.edges) {
    const box = boxes.get(edge.target);
    if (edge.kind === 'uses' && box !== undefined) {
      sorted.add(box);
    }
  }
  for (const figure of figures) {
    sorted.add(figure);
  }
  return [...sorted];
}

/** The four columns with their boxes. */
export function columnsOf(graph: CaseGraph): GraphColumn[] {
  // The ids that have at least one line, to see which files no figure was taken from.
  const linked = new Set<string>();
  for (const link of linksOf(graph)) {
    linked.add(link.from);
    linked.add(link.to);
  }

  const ratios: GraphBox[] = [];
  const figures: GraphBox[] = [];
  const places: GraphBox[] = [];
  const files: GraphBox[] = [];
  // The loan request comes after all pages, so it waits here.
  const loanRequest: GraphBox[] = [];

  for (const node of graph.nodes) {
    if (node.kind === 'ratio') {
      ratios.push(ratioBox(node));
    } else if (node.kind === 'figure') {
      figures.push(figureBox(node));
    } else if (node.kind === 'page') {
      const name = `Page ${node.page_number}`;
      places.push({ id: node.id, node, name, detail: node.filename, state: '', tone: 'quiet' });
    } else if (node.kind === 'document') {
      let state = '';
      if (!node.use_for_calculations) {
        state = 'Not used for ratios';
      } else if (!linked.has(node.id)) {
        state = 'No figures taken';
      }
      files.push({ id: node.id, node, name: node.filename, detail: '', state, tone: 'quiet' });
    } else if (linked.has(node.id)) {
      const detail = 'From the case';
      loanRequest.push({
        id: node.id,
        node,
        name: 'Loan request',
        detail,
        state: '',
        tone: 'quiet',
      });
    }
  }

  return [
    { title: 'Ratios', boxes: ratios, slot: 4.75 },
    { title: 'Figures', boxes: sortFigures(graph, figures), slot: 2.625 },
    { title: 'Found on', boxes: [...places, ...loanRequest], slot: 3.75 },
    { title: 'Files', boxes: files, slot: 4.75 },
  ];
}

/** The height of the picture in rem: that of the column that needs the most. */
export function heightOf(columns: GraphColumn[]) {
  let height = 0;
  for (const column of columns) {
    height = Math.max(height, column.boxes.length * column.slot);
  }
  return height;
}

/** The middle of each box when "count" boxes share "height" in equal slots. */
export function middlesOf(count: number, height: number) {
  const middles: number[] = [];
  for (let i = 0; i < count; i++) {
    middles.push(((i + 0.5) * height) / count);
  }
  return middles;
}

/** The lines between neighbouring columns. A link to a box that is not there has no line. */
export function linesOf(columns: GraphColumn[], links: GraphLink[], height: number): GraphLine[] {
  // Where each box is: its column and the middle of its slot.
  const places = new Map<string, { column: number; y: number }>();
  for (let i = 0; i < columns.length; i++) {
    const boxes = columns[i].boxes;
    const middles = middlesOf(boxes.length, height);
    for (let j = 0; j < boxes.length; j++) {
      places.set(boxes[j].id, { column: i, y: middles[j] });
    }
  }

  const lines: GraphLine[] = [];
  for (const link of links) {
    const from = places.get(link.from);
    const to = places.get(link.to);
    if (from === undefined || to === undefined || to.column !== from.column + 1) {
      continue;
    }
    lines.push({ ...link, gap: from.column, fromY: from.y, toY: to.y });
  }
  return lines;
}

/** The curve of a line, in a drawing that is 100 wide. */
export function curveOf(line: GraphLine) {
  return `M 0 ${line.fromY} C 50 ${line.fromY} 50 ${line.toY} 100 ${line.toY}`;
}

// Adds every box that can be reached from "start" in one direction.
function follow(start: string, links: GraphLink[], towardsFiles: boolean, reached: Set<string>) {
  const waiting = [start];
  while (waiting.length > 0) {
    const current = waiting.pop();
    for (const link of links) {
      let here = link.to;
      let next = link.from;
      if (towardsFiles) {
        here = link.from;
        next = link.to;
      }
      if (here === current && !reached.has(next)) {
        reached.add(next);
        waiting.push(next);
      }
    }
  }
}

/** The chosen box and everything linked to it. Each direction is followed on its own, so a
 *  figure does not bring in the other figures of its page. */
export function linkedTo(chosen: string, links: GraphLink[]): Set<string> {
  const files = new Set<string>();
  const ratios = new Set<string>();
  follow(chosen, links, true, files);
  follow(chosen, links, false, ratios);
  return new Set([chosen, ...files, ...ratios]);
}
