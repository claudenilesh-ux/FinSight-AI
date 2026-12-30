// Tests for the picture's boxes, lines and links. The graphs are the API's real answers for
// two sample cases; the expected boxes were worked out by hand (specs/ui-02, Evals).

import { CaseGraph } from '../api/cases-api';
import {
  columnsOf,
  curveOf,
  heightOf,
  linesOf,
  linkedTo,
  linksOf,
  middlesOf,
} from './graph-layout';
import { AL_NOOR, DUBAI_STAR } from './sample-graphs';

const PAGE_1 = 'page:doc-1:1';

// The ids linked to a box, sorted, without the box itself.
function linked(graph: CaseGraph, id: string) {
  const ids = [...linkedTo(id, linksOf(graph))];
  return ids.filter((other) => other !== id).sort();
}

// Only the linked ids of one kind, such as 'ratio', in sorted order.
function linkedOfKind(graph: CaseGraph, id: string, kind: string) {
  return linked(graph, id).filter((other) => other.startsWith(`${kind}:`));
}

function ids(graph: CaseGraph, column: number) {
  return columnsOf(graph)[column].boxes.map((box) => box.id);
}

describe('graph layout', () => {
  it('follows the current ratio to its figures, page and file', () => {
    expect(linked(AL_NOOR, 'ratio:current_ratio')).toEqual([
      'document:doc-1',
      'figure:total_current_assets',
      'figure:total_current_liabilities',
      PAGE_1,
    ]);
  });

  it('follows a file back to the ratios that use it', () => {
    expect(linkedOfKind(AL_NOOR, 'document:doc-1', 'ratio')).toEqual([
      'ratio:current_ratio',
      'ratio:debt_to_equity',
      'ratio:overdue_share',
    ]);
    // The draft summary gave no figure, because revenue is unclear.
    expect(linked(AL_NOOR, 'document:doc-4')).toEqual([]);
  });

  it('does not bring in the other figures of the same page', () => {
    expect(linked(AL_NOOR, 'figure:total_current_assets')).toEqual([
      'document:doc-1',
      PAGE_1,
      'ratio:current_ratio',
    ]);
  });

  it('links an unclear figure to its ratio but to no page', () => {
    expect(linked(AL_NOOR, 'figure:revenue')).toEqual(['ratio:net_profit_margin']);
  });

  it('says that a figure was entered by hand', () => {
    const nodes = DUBAI_STAR.nodes.map((node) => {
      if (node.kind === 'figure' && node.name === 'total_equity') {
        return { ...node, entered_by_analyst: true };
      }
      return node;
    });
    const states: string[] = [];
    for (const column of columnsOf({ ...DUBAI_STAR, nodes })) {
      for (const box of column.boxes) {
        if (box.state === 'By hand') {
          states.push(`${box.name} ${box.tone}`);
        }
      }
    }
    expect(states).toEqual(['Total equity quiet']);
  });

  it('links the loan request to the new loan only', () => {
    expect(linked(AL_NOOR, 'case:case-a')).toEqual([
      'figure:new_loan_payments',
      'ratio:debt_service_coverage_with_new_loan',
    ]);
  });

  // The answers spec 13b gives for the same questions (its Evals table, case A).
  const PAGES_OF_RATIOS: [string, string[]][] = [
    ['debt_service_coverage', ['page:doc-1:3']],
    ['debt_service_coverage_with_new_loan', ['page:doc-1:3']],
    ['current_ratio', ['page:doc-1:1']],
    ['overdue_share', ['page:doc-1:1', 'page:doc-1:3']],
    ['debt_to_equity', ['page:doc-1:1']],
    ['net_profit_margin', ['page:doc-1:2']],
  ];
  for (const [ratio, pages] of PAGES_OF_RATIOS) {
    it(`gives the pages of ${ratio} as the API does`, () => {
      expect(linkedOfKind(DUBAI_STAR, `ratio:${ratio}`, 'page')).toEqual(pages);
    });
  }

  it('gives the ratios of both Dubai Star files as the API does', () => {
    expect(linkedOfKind(DUBAI_STAR, 'document:doc-1', 'ratio')).toHaveLength(6);
    expect(linked(DUBAI_STAR, 'document:doc-2')).toEqual([]);
  });

  it('puts the figures in the order in which the ratios use them', () => {
    const names = ids(AL_NOOR, 1).map((id) => id.replace('figure:', ''));
    expect(names).toEqual([
      'operating_cash_flow',
      'interest_paid',
      'maintenance_spending',
      'principal_due',
      'interest_due',
      'new_loan_payments',
      'total_current_assets',
      'total_current_liabilities',
      'receivables_over_60_days_late',
      'trade_receivables',
      'short_term_debt',
      'long_term_debt',
      'total_equity',
      'net_profit',
      'revenue',
      'total_assets',
      'total_liabilities',
    ]);
  });

  it('keeps the order of the API for the other columns, with the loan request last', () => {
    expect(ids(AL_NOOR, 0)[0]).toBe('ratio:debt_service_coverage');
    expect(ids(AL_NOOR, 2)).toEqual([PAGE_1, 'page:doc-2:1', 'page:doc-3:1', 'case:case-a']);
    expect(ids(AL_NOOR, 3)).toEqual([
      'document:doc-1',
      'document:doc-2',
      'document:doc-3',
      'document:doc-4',
    ]);
  });

  it('puts each box in the middle of an equal slot', () => {
    expect(middlesOf(2, 40)).toEqual([10, 30]);
    expect(middlesOf(4, 40)).toEqual([5, 15, 25, 35]);
  });

  it('draws every link from the middle of one box to the middle of the other', () => {
    const columns = columnsOf(AL_NOOR);
    const links = linksOf(AL_NOOR);
    const height = heightOf(columns);
    const lines = linesOf(columns, links, height);
    expect(lines).toHaveLength(links.length);
    for (const line of lines) {
      const from = columns[line.gap].boxes;
      const to = columns[line.gap + 1].boxes;
      const fromIndex = from.findIndex((box) => box.id === line.from);
      const toIndex = to.findIndex((box) => box.id === line.to);
      expect(line.fromY).toBe(middlesOf(from.length, height)[fromIndex]);
      expect(line.toY).toBe(middlesOf(to.length, height)[toIndex]);
    }
    const curve = curveOf({ from: 'a', to: 'b', gap: 0, fromY: 5, toY: 30 });
    expect(curve).toBe('M 0 5 C 50 5 50 30 100 30');
  });

  it('does not draw which case a file belongs to, nor a line to a missing box', () => {
    for (const link of linksOf(AL_NOOR)) {
      expect(link.from).not.toBe('case:case-a');
    }
    const links = [{ from: 'ratio:current_ratio', to: 'figure:not_there' }];
    expect(linesOf(columnsOf(AL_NOOR), links, 40)).toEqual([]);
  });

  it('gives the tallest column enough room', () => {
    // 17 figures of 2.625 rem.
    expect(heightOf(columnsOf(AL_NOOR))).toBe(44.625);
  });

  it('says that a file of another company is not used', () => {
    const graph: CaseGraph = structuredClone(AL_NOOR);
    for (const node of graph.nodes) {
      if (node.kind === 'document' && node.document_id === 'doc-4') {
        node.use_for_calculations = false;
      }
    }
    expect(columnsOf(graph)[3].boxes[3].state).toBe('Not used for ratios');
  });

  it('keeps the loan request when the case has no loan terms', () => {
    const graph: CaseGraph = structuredClone(AL_NOOR);
    for (const node of graph.nodes) {
      if (node.kind === 'figure' && node.name === 'new_loan_payments') {
        node.status = 'missing';
        node.amount = null;
        node.currency = null;
      }
    }
    const box = columnsOf(graph)[1].boxes[5];
    expect([box.detail, box.state]).toEqual(['', 'Missing']);
    expect(linked(graph, 'case:case-a')).toContain('figure:new_loan_payments');
  });
});
