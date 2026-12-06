export type Tab = 'Dashboard'|'Jobs'|'Saved Searches'|'Companies'|'Applications'|'Review Queue'|'Documents'|'Automation'|'Sources'|'Analytics'|'Settings'|'Diagnostics'|'Pipeline'|'Profile'|'Career Stories'|'Learning'|'AI Settings'|'Activity';

export const MAIN_TABS: Tab[] = [
  'Dashboard',
  'Jobs',
  'Saved Searches',
  'Companies',
  'Applications',
  'Review Queue',
  'Documents',
  'Automation',
  'Sources',
  'Analytics',
  'Settings',
  'Diagnostics',
];

export const WORKSPACE_TABS: Tab[] = [
  'Pipeline',
  'Profile',
  'Career Stories',
  'Learning',
  'AI Settings',
  'Activity',
];

const NAVIGATION_SURFACES: Partial<Record<Tab, Tab>> = {
  'Dashboard': 'Activity',
  'Saved Searches': 'Jobs',
  'Companies': 'Sources',
  'Documents': 'Profile',
  'Automation': 'Sources',
  'Analytics': 'Learning',
  'Settings': 'AI Settings',
  'Diagnostics': 'Activity',
};

const NAVIGATION_ANCHORS: Partial<Record<Tab, string>> = {
  'Dashboard': 'dashboard',
  'Saved Searches': 'saved-searches',
  'Companies': 'companies',
  'Documents': 'documents',
  'Automation': 'automation',
  'Sources': 'sources',
  'Analytics': 'analytics',
  'Diagnostics': 'diagnostics',
};

export function navigationSurface(tab: Tab): Tab {
  return NAVIGATION_SURFACES[tab] || tab;
}

export function navigationAnchor(tab: Tab): string | undefined {
  return NAVIGATION_ANCHORS[tab];
}

export function tabTitle(tab: Tab): string {
  if(tab==='Dashboard')return 'Your workspace at a glance.';
  if(tab==='Jobs')return 'Find your next opportunity.';
  if(tab==='Saved Searches')return 'Manage reusable job searches.';
  if(tab==='Companies')return 'Explore company sources.';
  if(tab==='Applications')return 'Track application progress.';
  if(tab==='Review Queue')return 'Review application blockers.';
  if(tab==='Documents')return 'Review your generated documents.';
  if(tab==='Automation')return 'Manage scheduled discovery.';
  if(tab==='Sources')return 'Choose where to look.';
  if(tab==='Analytics')return 'Understand your match insights.';
  if(tab==='Settings')return 'Configure workspace settings.';
  if(tab==='Diagnostics')return 'Inspect local service health.';
  if(tab==='Pipeline')return 'Move opportunities forward.';
  if(tab==='Profile')return 'Your experience, in your words.';
  if(tab==='Career Stories')return 'Build reusable career stories.';
  if(tab==='Learning')return 'Understand your matches.';
  if(tab==='AI Settings')return 'Choose models by task.';
  return 'See what is happening.';
}

export type FirstRunNavigationTarget = {
  tab: Tab;
  anchor: string;
};

const FIRST_RUN_NAVIGATION: Record<string, FirstRunNavigationTarget> = {
  'create-profile':{tab:'Profile',anchor:'create-profile'},
  'upload-resume':{tab:'Profile',anchor:'upload-resume'},
  'review-extracted-facts':{tab:'Profile',anchor:'review-extracted-facts'},
  'configure-desired-jobs':{tab:'Sources',anchor:'configure-desired-jobs'},
  'configure-location':{tab:'Profile',anchor:'configure-location'},
  'configure-application-preferences':{tab:'Profile',anchor:'configure-application-preferences'},
  'configure-ai':{tab:'AI Settings',anchor:''},
  'enable-sources':{tab:'Sources',anchor:'enable-sources'},
};

export function firstRunNavigationTarget(stepId: string): FirstRunNavigationTarget | undefined {
  return FIRST_RUN_NAVIGATION[stepId];
}

type MainNavigationProps = {
  tab: Tab;
  jobsCount: number;
  applicationsCount: number;
  reviewQueueCount: number;
  onNavigate: (tab: Tab, anchor?: string) => void;
};

export function MainNavigation({
  tab,
  jobsCount,
  applicationsCount,
  reviewQueueCount,
  onNavigate,
}: MainNavigationProps) {
  const renderTab = (item: Tab) => <button
    key={item}
    data-navigation-destination={navigationSurface(item)}
    data-navigation-anchor={navigationAnchor(item)}
    aria-current={tab===item?'page':undefined}
    onClick={()=>onNavigate(item, navigationAnchor(item))}
  >
    {item}
    <span>{item==='Jobs'?jobsCount:item==='Applications'?applicationsCount:item==='Review Queue'?reviewQueueCount:''}</span>
  </button>;

  return <aside className="sidebar">
    <a className="brand" href="/">M<span>Jobs</span><small>YOUR LOCAL WORKSPACE</small></a>
    <nav aria-label="Main navigation">
      {MAIN_TABS.map(renderTab)}
    </nav>
    <details className="workspace-tools">
      <summary>Workspace tools</summary>
      <nav aria-label="Workspace tools">{WORKSPACE_TABS.map(renderTab)}</nav>
    </details>
    <div className="side-note">
      <strong>Built around your facts.</strong>
      <p>Discover opportunities, prepare truthful documents, and keep a clear record.</p>
      <span className="status">External submission OFF</span>
    </div>
  </aside>;
}
