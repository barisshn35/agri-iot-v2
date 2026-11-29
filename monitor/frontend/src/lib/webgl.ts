export type NetworkView = "map" | "layers" | "3d" | "table";
export const NETWORK_VIEWS: NetworkView[] = ["map", "layers", "3d", "table"];

export function webglSupported(doc: Document = document): boolean {
  try {
    const canvas = doc.createElement("canvas") as HTMLCanvasElement;
    return !!(canvas.getContext("webgl2") || canvas.getContext("webgl"));
  } catch {
    return false;
  }
}

export function resolveView(requested: string, webgl: boolean): NetworkView {
  const view = (NETWORK_VIEWS as string[]).includes(requested) ? (requested as NetworkView) : "map";
  return view === "3d" && !webgl ? "map" : view;
}

export const NARROW_PX = 640;

export function defaultView(width: number = typeof window === "undefined" ? 1024 : window.innerWidth): NetworkView {
  return width < NARROW_PX ? "layers" : "map";
}
