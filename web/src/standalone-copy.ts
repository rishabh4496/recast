export type RuntimeCopy = {
  unauthorized: string;
  connectionLost: string;
  jobStale: string;
  phoneAccessUnavailable: string;
};

const PINOKIO_COPY: RuntimeCopy = {
  unauthorized: "This browser address is not authorized by Recast. Open Recast through Pinokio on this computer.",
  connectionLost: "Connection to Recast was lost. This is the last reported progress; the job may still be running in Pinokio.",
  jobStale: "No job update has arrived for two minutes. Model loading or finalization can take longer; check Pinokio before stopping it.",
  phoneAccessUnavailable: "Stop Recast in Pinokio and click Update. If Pinokio then shows Install Python 3.12, click it to rebuild Recast before starting again.",
};

const STANDALONE_COPY: RuntimeCopy = {
  unauthorized: "This browser address is not authorized by Recast. Open Recast from the Recast desktop app on this computer.",
  connectionLost: "Connection to Recast was lost. This is the last reported progress; the job may still be running in the background.",
  jobStale: "No job update has arrived for two minutes. Model loading or finalization can take longer; check the Recast window before stopping it.",
  phoneAccessUnavailable: "Restart the Recast desktop app, or install the latest standalone release if phone access remains unavailable.",
};

export function isStandaloneMode(
  engine?: { standalone?: boolean } | null,
  userAgent?: string,
): boolean {
  if (engine?.standalone) return true;
  const ua = userAgent ?? (typeof navigator !== "undefined" ? navigator.userAgent : "");
  return ua.includes("RecastDesktop");
}

export function runtimeCopy(standalone: boolean): RuntimeCopy {
  return standalone ? STANDALONE_COPY : PINOKIO_COPY;
}
