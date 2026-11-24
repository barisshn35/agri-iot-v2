export function hashRoute(hash: string): string {
  return hash.replace(/^#\/?/, "").split("?")[0];
}

export function hashParams(hash: string): URLSearchParams {
  const index = hash.indexOf("?");
  return new URLSearchParams(index < 0 ? "" : hash.slice(index + 1));
}

export function hashParam(name: string): string | null {
  return hashParams(window.location.hash).get(name);
}

export function screenshotMode(): boolean {
  return hashParam("screenshot") === "1";
}
