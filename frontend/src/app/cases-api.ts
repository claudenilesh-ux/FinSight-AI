import { HttpClient } from '@angular/common/http';
import { inject, Injectable } from '@angular/core';

export interface CaseCreate {
  company_name: string;
  /** A string, because a JavaScript number cannot hold every money value exactly. */
  requested_amount: string;
  currency: 'AED' | 'USD';
}

export interface CreditCase extends CaseCreate {
  id: string;
  status: 'draft';
  created_at: string;
}

export interface CaseDocument {
  id: string;
  case_id: string;
  filename: string;
  size_bytes: number;
  page_count: number;
  pages_without_text: number[];
  uploaded_at: string;
}

export interface DocumentPage {
  page_number: number;
  text: string;
}

export interface Figure {
  name: string;
  status: 'found' | 'missing' | 'unclear';
  amount: string | null;
  currency: string | null;
  year: number | null;
  document_id: string | null;
  filename: string | null;
  page_number: number | null;
  problem: string | null;
}

export interface Ratio {
  name: string;
  question: string;
  formula: string;
  unit: 'times' | 'percent';
  value: string | null;
  problem: string | null;
  /** The sample limit, if there is one. A ratio has a minimum or a maximum, never both. */
  minimum: string | null;
  maximum: string | null;
  /** null when nothing was compared: no limit, or no value. */
  needs_review: boolean | null;
}

export interface Analysis {
  figures: Figure[];
  ratios: Ratio[];
  warnings: string[];
}

@Injectable({ providedIn: 'root' })
export class CasesApi {
  private readonly http = inject(HttpClient);

  // The dev server forwards /api to FastAPI (see proxy.conf.json), so no CORS setup is needed.
  list() {
    return this.http.get<CreditCase[]>('/api/cases');
  }

  create(payload: CaseCreate) {
    return this.http.post<CreditCase>('/api/cases', payload);
  }

  upload(caseId: string, file: File) {
    const body = new FormData();
    body.append('file', file);
    return this.http.post<CaseDocument>(`/api/cases/${caseId}/documents`, body);
  }
}
