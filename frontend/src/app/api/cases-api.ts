// This file describes the data we exchange with the API, and sends the requests.
// An "interface" lists the fields an object has and their types.
// The names match the Python models in the backend.

import { HttpClient } from '@angular/common/http';
import { inject, Injectable } from '@angular/core';

// What we send to create a case.
export interface CaseCreate {
  company_name: string;
  /** A string, because a JavaScript number cannot hold every money value exactly. */
  requested_amount: string;
  currency: 'AED' | 'USD';
  loan_months: number;
  /** Percent per year, as a string for the same reason as the amount. */
  interest_rate: string;
}

// A saved case: the same fields plus the ones the server adds.
export interface CreditCase extends Omit<CaseCreate, 'loan_months' | 'interest_rate'> {
  /** null for older cases, which were saved without these two. */
  loan_months: number | null;
  interest_rate: string | null;
  id: string;
  status: 'draft';
  created_at: string;
}

// Details of one uploaded PDF.
export interface CaseDocument {
  id: string;
  case_id: string;
  filename: string;
  size_bytes: number;
  page_count: number;
  pages_without_text: number[];
  uploaded_at: string;
}

// The text of one PDF page.
export interface DocumentPage {
  page_number: number;
  text: string;
}

// One number found in the PDFs, and where it was found.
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

// One calculated ratio and how it compares with its limit.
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

// The full result for one case.
export interface Analysis {
  figures: Figure[];
  ratios: Ratio[];
  warnings: string[];
}

// A service: one shared object that any component can ask for.
@Injectable({ providedIn: 'root' })
export class CasesApi {
  private readonly http = inject(HttpClient);

  // The dev server forwards /api to FastAPI (see proxy.conf.json), so no CORS setup is needed.
  // Get all cases.
  list() {
    return this.http.get<CreditCase[]>('/api/cases');
  }

  // Save a new case.
  create(payload: CaseCreate) {
    return this.http.post<CreditCase>('/api/cases', payload);
  }

  // Send one PDF. FormData is the standard way to send a file.
  upload(caseId: string, file: File) {
    const body = new FormData();
    body.append('file', file);
    return this.http.post<CaseDocument>(`/api/cases/${caseId}/documents`, body);
  }
}
