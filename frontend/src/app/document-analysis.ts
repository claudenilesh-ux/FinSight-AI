import { DecimalPipe } from '@angular/common';
import { httpResource } from '@angular/common/http';
import { Component, input } from '@angular/core';
import { Analysis, CaseDocument } from './cases-api';

@Component({
  imports: [DecimalPipe],
  selector: 'app-document-analysis',
  styleUrl: './document-analysis.css',
  templateUrl: './document-analysis.html',
})
export class DocumentAnalysis {
  readonly document = input.required<CaseDocument>();

  // The API does all the arithmetic. This component only shows the results.
  protected readonly analysis = httpResource<Analysis>(
    () => `/api/cases/${this.document().case_id}/documents/${this.document().id}/analysis`,
  );

  /** 'total_current_assets' becomes 'Total current assets'. */
  protected title(name: string) {
    const words = name.replaceAll('_', ' ');
    return words[0].toUpperCase() + words.slice(1);
  }
}
