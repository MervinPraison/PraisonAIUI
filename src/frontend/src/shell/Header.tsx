import { Menu, Moon, Search, SlidersHorizontal, Sun } from 'lucide-react'
import { useTheme } from 'next-themes'
import { Button } from '@/components/ui/button'
import { isMacPlatform, openCommandPalette, paletteShortcutLabel, preloadCommandPalette } from './palette'
import { Kbd } from '@/components/ui/kbd'
import type { ShellPage } from '@/sdk/manifest'
import { SHELL_SLOTS, Slot } from './Slot'
import { useSettingsSections } from '@/sdk/contributions'
import { useMainHasH1 } from '@/lib/useMainHasH1'
import { openSettingsDialog, preloadSettingsDialog } from './settingsForm'

type Mode = 'system' | 'light' | 'dark'
const MODE_LABEL: Record<Mode, string> = { system: 'System', light: 'Light', dark: 'Dark' }

function asMode(v: string | undefined): Mode {
  return v === 'light' || v === 'dark' ? v : 'system'
}

/** One-click toggle to the opposite colour mode (starts on OS system default; Command Palette offers Light / Dark / System directly). */
export function ModeToggle() {
  const { theme, resolvedTheme, setTheme } = useTheme()
  const mode = asMode(theme)
  const isDark = resolvedTheme === 'dark'
  const next: Mode = isDark ? 'light' : 'dark'
  const Icon = isDark ? Sun : Moon
  return (
    <Button
      variant="ghost"
      size="icon-sm"
      onClick={() => setTheme(next)}
      aria-label={`Theme: ${MODE_LABEL[mode]}. Switch to ${MODE_LABEL[next]}`}
      data-aiui-mode={mode}
      className="text-muted-foreground hover:text-foreground"
    >
      <Icon />
    </Button>
  )
}

/** Opens the settings dialog; shown only while some plugin contributes a section. */
function SettingsButton() {
  const sections = useSettingsSections()
  if (sections.length === 0) return null
  return (
    <Button
      variant="ghost"
      size="icon-sm"
      onClick={() => openSettingsDialog()}
      onPointerEnter={preloadSettingsDialog}
      onFocus={preloadSettingsDialog}
      aria-label="Plugin settings"
      aria-haspopup="dialog"
      data-aiui-settings-button=""
      className="text-muted-foreground hover:text-foreground"
    >
      <SlidersHorizontal />
    </Button>
  )
}

function SearchButton() {
  const shortcut = paletteShortcutLabel()
  return (
    <>
      <Button
        variant="outline"
        size="sm"
        onClick={openCommandPalette}
        onPointerEnter={preloadCommandPalette}
        onFocus={preloadCommandPalette}
        aria-label="Search pages and commands"
        aria-keyshortcuts={isMacPlatform() ? 'Meta+K' : 'Control+K'}
        className="hidden w-56 justify-start gap-2 font-normal text-muted-foreground md:inline-flex"
      >
        <Search />
        <span className="flex-1 text-left">Search…</span>
        <Kbd>{shortcut}</Kbd>
      </Button>
      <Button
        variant="ghost"
        size="icon-sm"
        onClick={openCommandPalette}
        aria-label="Search pages and commands"
        className="text-muted-foreground hover:text-foreground md:hidden"
      >
        <Search />
      </Button>
    </>
  )
}

export function ShellHeader({
  title,
  description,
  pageId = '',
  page,
  showMenuButton,
  onOpenMenu,
  onPreloadMenu,
}: {
  title: string
  description?: string
  /** The page on screen, handed to `header:actions` slot contributions. */
  pageId?: string
  page?: ShellPage
  showMenuButton: boolean
  onOpenMenu: () => void
  onPreloadMenu: () => void
}) {
  const mainHasH1 = useMainHasH1('aiui-main')
  return (
    <header
      data-aiui-shell-header=""
      className="flex h-12 shrink-0 items-center gap-2 border-b border-border bg-background px-3 md:px-4"
    >
      {showMenuButton && (
        <Button
          variant="ghost"
          size="icon-sm"
          onClick={onOpenMenu}
          onPointerEnter={onPreloadMenu}
          onFocus={onPreloadMenu}
          aria-label="Open navigation"
          className="-ml-1 text-muted-foreground hover:text-foreground md:hidden"
        >
          <Menu />
        </Button>
      )}
      <div className="flex min-w-0 flex-1 items-baseline gap-3">
        {mainHasH1 ? (
          <span data-aiui-frame-title="" className="truncate text-sm font-semibold text-foreground">{title}</span>
        ) : (
          <h1 data-aiui-frame-title="" className="truncate text-sm font-semibold text-foreground">{title}</h1>
        )}
        {description && (
          <p className="hidden min-w-0 truncate text-xs text-muted-foreground lg:block">{description}</p>
        )}
      </div>
      <div className="flex shrink-0 items-center gap-1">
        <Slot name={SHELL_SLOTS.headerActions} pageId={pageId} page={page} className="flex items-center gap-1" />
        <SearchButton />
        <SettingsButton />
        <ModeToggle />
      </div>
    </header>
  )
}

/** With the header hidden (layout.pageHeader=false) phones still need a way to open the nav. */
export function FloatingMenuButton({ onOpenMenu, onPreloadMenu }: { onOpenMenu: () => void; onPreloadMenu: () => void }) {
  return (
    <Button
      variant="outline"
      size="icon-sm"
      onClick={onOpenMenu}
      onPointerEnter={onPreloadMenu}
      onFocus={onPreloadMenu}
      aria-label="Open navigation"
      className="fixed top-2 left-2 z-[var(--z-sticky,20)] bg-background shadow-sm md:hidden"
    >
      <Menu />
    </Button>
  )
}
