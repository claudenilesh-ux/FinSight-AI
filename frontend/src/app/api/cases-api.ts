// This file describes the data we exchange with the API, and sends the requests.
// An "interface" lists the fields an object has and their types.
// The names match the Python models in the backend.

import { HttpClient } from '@angular/common/http';
import { inject, Injectable } from '@angular/core';
import { Observable } from 'rxjs';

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

// Where a PDF is in the background reading: waiting, being read, done, or failed.
export type DocumentStatus = 'queued' | 'processing' | 'ready' | 'failed';

// Details of one uploaded PDF.
export interface CaseDocument {
  id: string;
  case_id: string;
  filename: string;
  size_bytes: number;
  /** null until the background job has read the pages. */
  page_count: number | null;
  pages_without_text: number[];
  uploaded_at: string;
  status: DocumentStatus;
  /** Why it could not be read, only when status is 'failed'. */
  error: string | null;
  processed_at: string | null;
  /** How many times the background job has tried to read it. */
  tries: number;
}

// The text of one PDF page.
export interface DocumentPage {
  page_number: number;
  text: string;
}

// The financial period of a figure. Parts that could not be read are null.
export interface Period {
  /** 'point_in_time' is measured on one day (a balance sheet); 'period' adds up over time. */
  measurement: 'point_in_time' | 'period';
  frequency: 'annual' | 'half_year' | 'quarterly' | 'monthly' | null;
  financial_year: number | null;
  /** Dates as 'YYYY-MM-DD'. */
  start: string | null;
  end: string | null;
}

// What the API checked about one uploaded document before using its figures.
export interface DocumentCheck {
  document_id: string;
  filename: string;
  document_type:
    | 'financial_statement'
    | 'balance_sheet'
    | 'debt_schedule'
    | 'receivables_ageing'
    | 'credit_policy'
    | 'analyst_notes'
    | 'unknown';
  company_found: string | null;
  ownership: 'verified' | 'mismatch' | 'unverified';
  use_for_calculations: boolean;
  use_for_questions: 'yes' | 'no' | 'pending';
  problem: string | null;
}

// One number found in the PDFs, and where it was found.
export interface Figure {
  name: string;
  status: 'found' | 'missing' | 'unclear';
  amount: string | null;
  currency: string | null;
  year: number | null;
  period: Period | null;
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
  documents: DocumentCheck[];
  figures: Figure[];
  ratios: Ratio[];
  warnings: string[];
  /** Documents still waiting or being read. Their figures are not included yet. */
  documents_processing: number;
  /** Documents that failed. They are left out of the results. */
  documents_failed: number;
}

// One source of an explanation: a PDF page that holds a figure the ratio uses.
export interface ExplanationSource {
  document_id: string;
  filename: string;
  page_number: number;
}

// A short explanation of one ratio, written by a language model.
// The numbers in it were checked by the API against the results.
export interface Explanation {
  ratio: string;
  /** 'withheld': it had a number that is not in the results. 'unavailable': no usable answer. */
  status: 'ok' | 'withheld' | 'unavailable';
  /** The text, only when status is 'ok'. */
  explanation: string | null;
  /** Why there is no text, or null when status is 'ok'. */
  reason: string | null;
  sources: ExplanationSource[];
  model: string;
  prompt_version: string;
}

// A service: one shared object that any component can ask for.
@Injectable({ providedIn: 'root' })
export class CasesApi {
  private readonly http = inject(HttpClient);

  // The dev server forwards /api to FastAPI (see proxy.conf.json), so no CORS setup is needed.
  // Get one page of cases, newest first. "offset" is how many cases to skip,
  // "limit" is how many to send at most.
  list(limit: number, offset: number) {
    return this.http.get<CreditCase[]>(`/api/cases?limit=${limit}&offset=${offset}`);
  }

  // Save a new case.
  create(payload: CaseCreate) {
    return this.http.post<CreditCase>('/api/cases', payload);
  }

  // Send one PDF. FormData is the standard way to send a file.
  // The API answers 202 at once with the document as "queued": the pages are read later,
  // in a background job.
  upload(caseId: string, file: File) {
    const body = new FormData();
    body.append('file', file);
    return this.http.post<CaseDocument>(`/api/cases/${caseId}/documents`, body);
  }

  // Delete one PDF from a case. The API answers 204 with no body.
  deleteDocument(caseId: string, documentId: string) {
    return this.http.delete<void>(`/api/cases/${caseId}/documents/${documentId}`);
  }

  // Ask for a plain-language explanation of one ratio. The request has no body.
  // It can take up to a minute, because a language model writes the answer.
  explain(caseId: string, ratioName: string): Observable<Explanation> {
    return this.http.post<Explanation>(
      `/api/cases/${caseId}/ratios/${ratioName}/explanation`,
      null,
    );
  }
}
