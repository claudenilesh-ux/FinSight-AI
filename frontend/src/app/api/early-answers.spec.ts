// Tests for handing the early answers of index.html to the app.

import { HttpClient, provideHttpClient, withInterceptors } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { firstValueFrom } from 'rxjs';
import { useEarlyAnswer } from './early-answers';

const ADDRESS = '/api/cases?limit=21&offset=0';

function setUp() {
  TestBed.configureTestingModule({
    providers: [provideHttpClient(withInterceptors([useEarlyAnswer])), provideHttpClientTesting()],
  });
  return { client: TestBed.inject(HttpClient), http: TestBed.inject(HttpTestingController) };
}

afterEach(() => {
  window.earlyAnswers = undefined;
  vi.restoreAllMocks();
});

it('uses an early answer once, then asks the API again', async () => {
  const { client, http } = setUp();
  window.earlyAnswers = { [ADDRESS]: Promise.resolve(['early']) };
  expect(await firstValueFrom(client.get(ADDRESS))).toEqual(['early']);
  http.expectNone(ADDRESS);

  const second = firstValueFrom(client.get(ADDRESS));
  http.expectOne(ADDRESS).flush(['new']);
  expect(await second).toEqual(['new']);
});

it('asks the API itself when the early request failed', async () => {
  const { client, http } = setUp();
  window.earlyAnswers = { [ADDRESS]: Promise.reject(new Error('The early request failed.')) };
  const answer = firstValueFrom(client.get(ADDRESS));
  await new Promise((done) => setTimeout(done)); // Let the failed answer arrive.
  http.expectOne(ADDRESS).flush(['new']);
  expect(await answer).toEqual(['new']);
});

it('sends requests for other addresses, and requests that save something', () => {
  const { client, http } = setUp();
  window.earlyAnswers = { [ADDRESS]: Promise.resolve(['early']) };
  client.get('/api/cases?limit=21&offset=20').subscribe();
  client.post(ADDRESS, {}).subscribe();
  http.expectOne('/api/cases?limit=21&offset=20').flush([]);
  http.expectOne({ method: 'POST', url: ADDRESS }).flush({});
  http.verify();
});

it('does not use an early answer later than 10 seconds after the page opened', () => {
  const { client, http } = setUp();
  window.earlyAnswers = { [ADDRESS]: Promise.resolve(['early']) };
  vi.spyOn(performance, 'now').mockReturnValue(10_001);
  client.get(ADDRESS).subscribe();
  http.expectOne(ADDRESS).flush([]);
  http.verify();
});
