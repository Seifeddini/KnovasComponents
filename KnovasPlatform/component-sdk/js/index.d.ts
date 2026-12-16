export interface ComponentOptions {
  /** A short key, such as `bexio-invoice-sync`. */
  name: string;
  /** The component's public identifier, `knv_sig_XXXX-XXXX-XXXX-XXXX`. Not a secret. */
  signature: string;
  /** What it reads from, as a short key. `from` or `to` is needed. */
  from?: string;
  /** What it writes to, as a short key. */
  to?: string;
  /** The Platform's address. Default: KNOVAS_PLATFORM_URL. */
  platform?: string;
  /** Where its private key is kept. Default: KNOVAS_KEY_DIR, else ./.knovas. */
  keyDir?: string;
  /** Its one-time token, for the first start. Default: KNOVAS_COMPONENT_TOKEN. */
  token?: string;
  /** Called when a report fails. Default: one warning on the console. */
  onReportError?: (error: Error) => void;
}
export interface Component {
  readonly name: string;
  readonly signature: string;
  run<P, R>(payload: P, work: (payload: P) => R | Promise<R>): Promise<R>;
  flush(): Promise<void>;
}
export class KnovasError extends Error {
  code?: string;
  status?: number;
}
export function component(options: ComponentOptions): Component;
export function register(options: { signature: string; token: string; platform?: string; keyDir?: string }):
  Promise<{ name: string; signature: string }>;
