import { useMenuPrefs } from '../utils/menuPrefs';
import { useFeatureFlag } from '../utils/featureFlags';
import { INSTALLED_SURFACES } from './surfaceAtlas';
import { visibleDestination } from './workspaceIndex';
import { useMemo, useSyncExternalStore } from 'react';
import { useWindowDimensions } from 'react-native';

const subscribe = () => () => {};
const client = () => true;
const server = () => false;

/** Expo prerenders without a viewport. Keep the initial HTML stable until hydration. */
export function useWorkspaceWidth() {
  const { width } = useWindowDimensions();
  const measured = useSyncExternalStore(subscribe, client, server);
  return measured ? width : 0;
}

export function useWorkspaceSurfaces() {
  const { hidden } = useMenuPrefs();
  const collab = useFeatureFlag('experimental_collab');
  const audit = useFeatureFlag('show_route_audit');
  return useMemo(() => INSTALLED_SURFACES.filter(item =>
    visibleDestination(item.href, item.menuId ?? item.id, { hidden, collab, audit })),
  [hidden, collab, audit]);
}
