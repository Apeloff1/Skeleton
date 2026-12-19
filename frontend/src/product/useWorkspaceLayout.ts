import { useMenuPrefs } from '../utils/menuPrefs';
import { useFeatureFlag } from '../utils/featureFlags';
import { INSTALLED_SURFACES } from './surfaceAtlas';
import { visibleDestination } from './workspaceIndex';
import { useMemo, useSyncExternalStore } from 'react';
import { useWindowDimensions } from 'react-native';

const subscribe = () => () => {};
const client = () => true;
const server = () => false;

/** Static Expo pages lack both a viewport and the browser's deep-link query.
 * Match that HTML for the first render, then resolve the client inputs. */
export function useWorkspaceHydrated() {
  return useSyncExternalStore(subscribe, client, server);
}

export function useWorkspaceWidth() {
  const { width } = useWindowDimensions();
  const measured = useWorkspaceHydrated();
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
