import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { App } from './app';
import { CreditCase } from './cases-api';

const SAVED: CreditCase = {
  id: 'b35f6d21-4f44-4cfd-9c7d-ba41108c84c8',
  company_name: 'Dubai Star Trading LLC',
  requested_amount: '250000.50',
  currency: 'AED',
  status: 'draft',
  created_at: '2026-12-21T05:20:44Z',
};

describe('App', () => {
  let fixture: ComponentFixture<App>;
  let http: HttpTestingController;
  let page: HTMLElement;

  beforeEach(async () => {
    TestBed.configureTestingModule({
      imports: [App],
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    fixture = TestBed.createComponent(App);
    http = TestBed.inject(HttpTestingController);
    page = fixture.nativeElement;
    await fixture.whenStable();
  });

  afterEach(() => http.verify());

  async function fillAndSubmit(company: string, amount: string) {
    for (const [id, value] of [
      ['company', company],
      ['amount', amount],
    ]) {
      const input = page.querySelector<HTMLInputElement>(`#${id}`)!;
      input.value = value;
      input.dispatchEvent(new Event('input'));
    }
    page.querySelector('form')!.dispatchEvent(new Event('submit'));
    await fixture.whenStable();
  }

  it('shows the cases from the API', async () => {
    http.expectOne('/api/cases').flush([SAVED]);
    await fixture.whenStable();
    const row = page.querySelector('tbody tr')!.textContent;
    expect(row).toContain('Dubai Star Trading LLC');
    expect(row).toContain('AED 250,000.50');
  });

  it('sends the amount as an exact string, then reloads the list', async () => {
    http.expectOne('/api/cases').flush([]);
    await fillAndSubmit('Dubai Star Trading LLC', '250000.50');

    const post = http.expectOne({ method: 'POST', url: '/api/cases' });
    expect(post.request.body).toEqual({
      company_name: 'Dubai Star Trading LLC',
      requested_amount: '250000.50',
      currency: 'AED',
    });
    post.flush(SAVED);
    http.expectOne({ method: 'GET', url: '/api/cases' }).flush([SAVED]);
    await fixture.whenStable();
    expect(page.querySelectorAll('tbody tr').length).toBe(1);
  });

  it.each(['0', '-5', '10.555', '250,000', 'abc'])('does not send amount %s', async (amount) => {
    http.expectOne('/api/cases').flush([]);
    await fillAndSubmit('Dubai Star Trading LLC', amount);
    http.expectNone({ method: 'POST', url: '/api/cases' });
    expect(page.querySelector('#amount-error')!.textContent).toContain('above zero');
  });

  it('keeps the typed values when saving fails', async () => {
    http.expectOne('/api/cases').flush([]);
    await fillAndSubmit('Dubai Star Trading LLC', '100');
    http
      .expectOne({ method: 'POST', url: '/api/cases' })
      .flush(null, { status: 500, statusText: 'Server Error' });
    await fixture.whenStable();
    expect(page.querySelector('form [role=alert]')!.textContent).toContain('was not saved');
    expect(page.querySelector<HTMLInputElement>('#company')!.value).toBe('Dubai Star Trading LLC');
  });
});
