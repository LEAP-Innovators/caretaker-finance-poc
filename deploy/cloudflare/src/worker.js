/**
 * Browser entry for the Caretaker PoC on AKS: https://primitives.nxleap.com/
 * Proxies to APIM https://api.thebloom.farm/qa/caretaker/ (same paths the app expects behind a gateway).
 */
const ORIGIN = "https://api.thebloom.farm";
const API_PREFIX = "/qa/caretaker";

export default {
  async fetch(request) {
    const inbound = new URL(request.url);
    let path = inbound.pathname;
    if (path === "") {
      path = "/";
    }
    const upstream = new URL(`${ORIGIN}${API_PREFIX}${path}${inbound.search}`);
    const headers = new Headers(request.headers);
    headers.set("Host", "api.thebloom.farm");
    return fetch(
      new Request(upstream, {
        method: request.method,
        headers,
        body: request.body,
        redirect: "manual",
      }),
    );
  },
};