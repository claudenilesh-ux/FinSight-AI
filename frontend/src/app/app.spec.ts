// Tests for the main screen. Run them from the frontend folder with: npm test
// No real API is used. The tests catch each request and send back a made-up answer.

import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { App } from './app';
import { CreditCase } from './cases-api';

// A made-up case that the pretend API returns.
const SAVED: CreditCase = {
  id: 'b35f6d21-4f44-4cfd-9c7d-ba41108c84c8',
  company_name: 'Dubai Star Trading LLC',
  requested_amount: '250000.50',
  currency: 'AED',
  status: 'draft',
  created_at: '2026-12-21T05:20:44Z',
};

const DOCUMENTS = `/api/cases/${SAVED.id}/documents`;

describe('App', () => {
  let fixture: ComponentFixture<App>;
  let http: HttpTestingController;
  let page: HTMLElement;

  // Runs before every test: build a fresh screen.
  beforeEach(async () => {
    // jsdom has no modal dialogs yet.
    HTMLDialogElement.prototype.close ??= () => {};
    TestBed.configureTestingModule({
      imports: [App],
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    fixture = TestBed.createComponent(App);
    http = TestBed.inject(HttpTestingController);
    page = fixture.nativeElement;
    await fixture.whenStable();
  });

  // Runs after every test: fail if a request was sent that we did not expect.
  afterEach(() => http.verify());

  // Type into the form and submit it, like a user would.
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

  /** Not whenStable(): it would wait for the documents request, which has no answer yet. */
  async function render() {
    await new Promise((done) => setTimeout(done));
    fixture.detectChanges();
  }

  it('shows the cases from the API and opens the newest one', async () => {
    http.expectOne('/api/cases').flush([SAVED, { ...SAVED, id: 'older', company_name: 'Older' }]);
    await render();
    const cases = page.querySelectorAll('nav li');
    expect(cases.length).toBe(2);
    expect(cases[0].textContent).toContain('Dubai Star Trading LLC');
    expect(cases[0].textContent).toContain('AED 250,000.50');
    expect(page.querySelector('h1')!.textContent).toBe('Dubai Star Trading LLC');
    http.expectOne(DOCUMENTS).flush([]);
  });

  it('sends the amount as an exact string, then opens the new case', async () => {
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
    await render();
    expect(page.querySelectorAll('nav li').length).toBe(1);
    expect(page.querySelector('h1')!.textContent).toBe('Dubai Star Trading LLC');
    http.expectOne(DOCUMENTS).flush([]);
  });

  it.each(['0', '-5', '10.555', '250,000', 'abc'])('does not send amount %s', async (amount) => {
    http.expectOne('/api/cases').flush([]);
    await fillAndSubmit('Dubai Star Trading LLC', amount);
    http.expectNone({ method: 'POST', url: '/api/cases' });
    expect(page.querySelector('#amount-error')!.textContent).toContain('above zero');
  });

  it('sends the chosen currency, and only shows errors after typing or submitting', async () => {
    http.expectOne('/api/cases').flush([]);
    page.querySelector('#company')!.dispatchEvent(new Event('blur'));
    await fixture.whenStable();
    expect(page.querySelector('#company-error')!.textContent!.trim()).toBe('');

    const [, usd] = page.querySelectorAll<HTMLInputElement>('input[type=radio]');
    usd.click();
    await fillAndSubmit('Dubai Star Trading LLC', '100');
    const post = http.expectOne({ method: 'POST', url: '/api/cases' });
    expect(post.request.body.currency).toBe('USD');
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
