/** One explicit local export of the current build. Never contacts a builder. */
import React from 'react';
import { getAuthEpoch } from '../auth/gameforgeAuth';
import { shareGodotSourceArchive } from '../skeletonForge/shareSourceArchive';
import type { RunPayload } from '../skeletonForge/types';

export interface GodotDownload {
  onExport?: () => void;
  exportBusy: boolean;
  exportError: string | null;
}

export function useGodotDownload(payload: RunPayload | null): GodotDownload {
  const epoch = getAuthEpoch();
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const active = React.useRef<symbol | null>(null);
  React.useEffect(() => {
    setBusy(false);
    setError(null);
    return () => { active.current = null; };
  }, [payload, epoch]);

  const save = React.useCallback(() => {
    if (active.current || epoch !== getAuthEpoch() || payload?.succeeded !== true
        || payload.source_export?.status !== 'ready') return;
    const token = Symbol();
    const current = () => active.current === token && epoch === getAuthEpoch();
    active.current = token;
    setBusy(true);
    setError(null);
    void shareGodotSourceArchive(payload, current).catch(() => {
      if (current()) setError('Could not verify or save this ZIP. Check file sharing and available space, then retry this same export.');
    }).finally(() => {
      if (current()) { active.current = null; setBusy(false); }
    });
  }, [epoch, payload]);
  return {
    onExport: payload?.succeeded === true && payload.source_export?.status === 'ready' ? save : undefined,
    exportError: error,
    exportBusy: busy,
  };
}
