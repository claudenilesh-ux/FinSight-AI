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
}
