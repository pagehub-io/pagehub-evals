/**
 * TypeScript shapes and runtime detector for the open DeviceRun HTTP contract
 * (see specs/device-run-contract.md and api/device_runs/schemas.py).
 */

export type DevicePlatform = 'ios' | 'android';

export type DeviceRunStatus =
  | 'queued'
  | 'running'
  | 'passed'
  | 'failed'
  | 'errored'
  | 'stopped'
  | 'cancelled';

export type DeviceCheckStatus = 'passed' | 'failed' | 'skipped' | 'errored';

export type DeviceCheckResult = {
  name: string;
  status: DeviceCheckStatus;
  duration_ms: number;
  message?: string | null;
  device?: string | null;
};

export type DeviceCrashRecord = {
  process: string;
  signal?: string | null;
  message: string;
  device?: string | null;
  stack_excerpt?: string | null;
};

export type DeviceRunPayload = {
  id: string;
  status: DeviceRunStatus;
  platform: DevicePlatform;
  app_version: string;
  checks: DeviceCheckResult[];
  crashes: DeviceCrashRecord[];
  metered_minutes: number;
  artifact_urls: string[];
  provider?: string | null;
  device_pool?: string | null;
  error?: string | null;
};

const VALID_PLATFORMS = new Set<string>(['ios', 'android']);
const VALID_STATUSES = new Set<string>([
  'queued',
  'running',
  'passed',
  'failed',
  'errored',
  'stopped',
  'cancelled',
]);

export function isSafeHttpUrl(url: string): boolean {
  return /^https?:\/\/[^\s]+$/i.test(url);
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}

/**
 * Detect whether a step's ``response_body_excerpt`` conforms to the open
 * DeviceRun contract so the operator UI can render a rich DeviceRunCard.
 */
export function parseDeviceRunPayload(body: unknown): DeviceRunPayload | null {
  if (!isRecord(body)) return null;
  if (typeof body.status !== 'string' || !VALID_STATUSES.has(body.status)) return null;
  if (typeof body.platform !== 'string' || !VALID_PLATFORMS.has(body.platform)) return null;
  if (typeof body.app_version !== 'string' || body.app_version.length === 0) return null;
  if (!Array.isArray(body.checks) || !Array.isArray(body.crashes)) return null;
  if (typeof body.metered_minutes !== 'number' || !Number.isFinite(body.metered_minutes)) {
    return null;
  }
  if (!Array.isArray(body.artifact_urls)) return null;

  const checks: DeviceCheckResult[] = [];
  for (const item of body.checks) {
    if (!isRecord(item) || typeof item.name !== 'string' || typeof item.status !== 'string') {
      return null;
    }
    checks.push({
      name: item.name,
      status: item.status as DeviceCheckStatus,
      duration_ms: typeof item.duration_ms === 'number' ? item.duration_ms : 0,
      message: typeof item.message === 'string' ? item.message : null,
      device: typeof item.device === 'string' ? item.device : null,
    });
  }

  const crashes: DeviceCrashRecord[] = [];
  for (const item of body.crashes) {
    if (!isRecord(item) || typeof item.process !== 'string' || typeof item.message !== 'string') {
      return null;
    }
    crashes.push({
      process: item.process,
      signal: typeof item.signal === 'string' ? item.signal : null,
      message: item.message,
      device: typeof item.device === 'string' ? item.device : null,
      stack_excerpt: typeof item.stack_excerpt === 'string' ? item.stack_excerpt : null,
    });
  }

  const artifactUrls = body.artifact_urls.filter(
    (u): u is string => typeof u === 'string' && isSafeHttpUrl(u),
  );

  return {
    id: typeof body.id === 'string' ? body.id : '',
    status: body.status as DeviceRunStatus,
    platform: body.platform as DevicePlatform,
    app_version: body.app_version,
    checks,
    crashes,
    metered_minutes: body.metered_minutes,
    artifact_urls: artifactUrls,
    provider: typeof body.provider === 'string' ? body.provider : null,
    device_pool: typeof body.device_pool === 'string' ? body.device_pool : null,
    error: typeof body.error === 'string' ? body.error : null,
  };
}
