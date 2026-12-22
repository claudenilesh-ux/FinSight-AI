import { provideHttpClient, withInterceptors } from '@angular/common/http';
import { ApplicationConfig, provideBrowserGlobalErrorListeners } from '@angular/core';
import { useEarlyAnswer } from './api/early-answers';

// Settings for the whole app. provideHttpClient() lets us call the API.
// useEarlyAnswer uses the answers that index.html already asked for.
export const appConfig: ApplicationConfig = {
  providers: [
    provideBrowserGlobalErrorListeners(),
    provideHttpClient(withInterceptors([useEarlyAnswer])),
  ],
};
