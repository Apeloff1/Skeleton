/** Search joins existing route and capability owners. Selecting a result only navigates. */
import { INSTALLED_SURFACES } from './surfaceAtlas.ts';
import { PRODUCT_CAPABILITIES } from './productCatalog.ts';

export const MAIN_DESKS = [
  { title: 'Jeeves', description: 'Plan a game and revisit private notes.', href: '/ai-chat' },
  { title: 'Dragon', description: 'Review sources and trace evidence.', href: '/dragon-research' },
  { title: 'Forge', description: 'Tune mechanics and export a project.', href: '/forge-operator' },
  { title: 'Projects', description: 'Edit saved briefs and compare versions.', href: '/skeleton-studio' },
  { title: 'Builds', description: 'Reopen a build or download its files.', href: '/my-builds?source=forge' },
] as const;

type Tool = {
  href: string;
  title: string;
  detail: string;
  group: string;
  id: string;
  search: string;
};

function normalize(text: string) {
  return text.toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '').replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
}
function makeIndex(): readonly Tool[] {
  const tools = new Map<string, Tool>();
  for (const item of INSTALLED_SURFACES) {
    // The operation and capability pages need specific identifiers. The root
    // enters the crash recovery launcher. Normal home is /product.
    if (['/', '/operation', '/capability'].includes(item.href)) continue;
    const id = item.menuId ?? item.id;
    tools.set(item.href, {
      href: item.href, title: item.title, detail: item.description, group: item.pillar, id,
      search: normalize([item.title, item.description, item.href, item.pillar].join(' ')),
    });
  }
  for (const desk of MAIN_DESKS) {
    const item = tools.get(desk.href.split('?')[0]);
    if (item) item.search += ' ' + normalize(desk.title);
  }
  for (const cap of PRODUCT_CAPABILITIES) {
    const common = [cap.title, cap.pillar, cap.backendSurface].join(' ');
    tools.set(cap.href, {
      href: cap.href, title: cap.title, detail: cap.description, id: 'capability.' + cap.id,
      group: 'Workspace', search: normalize(common + ' ' + cap.description),
    });
    for (const a of cap.actions) {
      const alias = normalize([common, a.title, a.description, a.navigationId, a.operation].join(' '));
      for (const target of [a.href, a.legacyHref]) {
        if (!target) continue;
        const existing = tools.get(target);
        if (existing) existing.search += ' ' + alias;
      }
      if (a.operation) {
        const href = '/operation?capability=' + encodeURIComponent(cap.id) + '&action=' + encodeURIComponent(a.id);
        tools.set(href, {
          href, title: a.title, detail: a.description, group: 'Review action',
          id: 'action.' + cap.id + '.' + a.id, search: alias,
        });
      }
    }
  }
  return [...tools.values()];
}

export const WORKSPACE_TOOLS = makeIndex();
export type SearchPreferences = {
  pinned: readonly string[]; hidden: readonly string[];
  collab: boolean; audit: boolean;
};

export function visibleDestination(href: string, id: string, prefs: Omit<SearchPreferences, 'pinned'>) {
  if (href === '/' || prefs.hidden.includes(id)) return false;
  if (href === '/collab' || href === '/collaboration') return prefs.collab;
  if (href === '/audit-routes') return prefs.audit;
  return true;
}

export function findTools(query: string, prefs: SearchPreferences): Tool[] {
  const term = normalize(query.slice(0, 180));
  if (query.trim() && !term) return [];
  const words = term.split(' ');
  const pins = new Set(prefs.pinned);
  return WORKSPACE_TOOLS.filter(tool =>
    visibleDestination(tool.href, tool.id, prefs)
    && words.every(word => tool.search.includes(word)),
  ).map(tool => {
    const title = normalize(tool.title);
    const score = term && (title === term || normalize(tool.href) === term) ? 0
      : pins.has(tool.id) ? 1 : term && title.startsWith(term) ? 2
        : term && title.includes(term) ? 3 : tool.group === 'Review action' ? 5 : 4;
    return { tool, score };
  }).sort((a,b) => a.score - b.score || a.tool.title.localeCompare(b.tool.title))
    .map(row => row.tool);
}
