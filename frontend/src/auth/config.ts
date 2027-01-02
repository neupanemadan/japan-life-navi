import { WebStorageStateStore } from "oidc-client-ts";
import type { AuthProviderProps } from "react-oidc-context";

// Authorization code + PKCE with a public client (plan §13, ADR-016). The defaults are the
// local Keycloak realm; production sets VITE_OIDC_* at build time.
export const oidcConfig: AuthProviderProps = {
  authority: import.meta.env.VITE_OIDC_AUTHORITY ?? "http://localhost:8180/realms/jln",
  client_id: import.meta.env.VITE_OIDC_CLIENT_ID ?? "jln-web",
  redirect_uri: `${window.location.origin}/`,
  post_logout_redirect_uri: `${window.location.origin}/`,
  scope: "openid read plan",
  // Tokens live in this tab only (sessionStorage), and are renewed with the refresh token.
  userStore: new WebStorageStateStore({ store: window.sessionStorage }),
  automaticSilentRenew: true,
  // Remove ?code=…&state=… from the address bar after sign-in.
  onSigninCallback: () => {
    window.history.replaceState({}, document.title, window.location.pathname);
  },
};
