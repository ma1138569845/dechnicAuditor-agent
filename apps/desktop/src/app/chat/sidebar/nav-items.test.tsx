// @vitest-environment jsdom
import { act, cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, expect, it, vi } from 'vitest'

import { SidebarProvider } from '@/components/ui/sidebar'
import { discoverBundledPlugins } from '@/contrib/plugins'
import { $pluginDecisions } from '@/contrib/plugins-store'
import { I18nProvider } from '@/i18n'
import { en } from '@/i18n/en'

import { ChatSidebar } from './index'

vi.mock('@/plugins/kanban/api', async () => ({
  ...(await vi.importActual<object>('@/plugins/kanban/api')),
  bindApi: () => () => {}
}))

const noop = () => {}
const noopAsync = async () => {}

/** One list feeds the classic sidebar and the redesign's rail, so a row that only
 *  exists in a stale local copy of that list silently disappears from both. */
function renderSidebar() {
  return render(
    <I18nProvider>
      <MemoryRouter initialEntries={['/']}>
        <SidebarProvider>
          <ChatSidebar
            currentView="chat"
            onArchiveSession={noop}
            onBranchSession={noop}
            onDeleteSession={noop}
            onLoadMoreSessions={noop}
            onManageCronJob={noop}
            onNavigate={noop}
            onNewSessionInWorkspace={noop}
            onNewSessionSplit={noop}
            onResumeSession={noop}
            onRetrySessions={noopAsync}
            onTriggerCronJob={noopAsync}
          />
        </SidebarProvider>
      </MemoryRouter>
    </I18nProvider>
  )
}

afterEach(cleanup)

it('keeps the fork’s own destinations in the shared nav list', () => {
  renderSidebar()

  expect(screen.getByRole('button', { name: en.sidebar.nav.knowledge })).toBeTruthy()
  expect(screen.getByRole('button', { name: en.sidebar.nav.office })).toBeTruthy()
})

it('renders a plugin’s contributed nav row beside them', () => {
  act(() => {
    $pluginDecisions.set({ kanban: true })
    discoverBundledPlugins()
  })
  renderSidebar()

  expect(screen.getByRole('button', { name: 'Kanban' })).toBeTruthy()
})
