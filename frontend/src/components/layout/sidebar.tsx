import { MenuIcon, SearchIcon } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useLocation } from "wouter";

import { ConnectionIndicator, TelemetryIndicators } from "@/components/shared/system-health";
import { ThemeToggle } from "@/components/shared/theme-toggle";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { BREAKPOINT_SIDEBAR, useMediaQuery } from "@/hooks/use-media-query";
import { useUptimeSeconds } from "@/hooks/use-uptime-seconds";
import { cn } from "@/lib/utils";
import { useAppStore } from "@/state/store";
import { HOME_PATH, NAV_PAGES } from "@/utils/app-routes";
import { formatUptime } from "@/utils/format";

interface SidebarProps {
  onOpenJump: () => void;
  /** Where focus goes after the phone menu is used to change pages. */
  mainContentId: string;
}

function Brand() {
  return (
    <Link
      href={HOME_PATH}
      className="px-2 text-lg font-bold text-[var(--look-ink)] no-underline hover:text-[var(--look-ink)] hover:no-underline"
      aria-label="Hassette home"
    >
      Hassette
    </Link>
  );
}

function NavLinks({ onPick }: { onPick?: () => void }) {
  const [location] = useLocation();

  return (
    <nav aria-label="Main navigation">
      <ul className="m-0 flex list-none flex-col gap-0.5 p-0">
        {NAV_PAGES.map((page) => {
          const isActive = location.startsWith(page.path);
          return (
            <li key={page.path}>
              <Link
                href={page.path}
                onClick={onPick}
                className={cn(
                  "flex items-center rounded-md px-2 py-1.5 text-[var(--look-ink-dim)] no-underline hover:bg-[var(--look-hover)] hover:no-underline max-sidebar:min-h-[var(--size-touch)] max-sidebar:px-3",
                  isActive &&
                    "bg-[var(--look-accent-bg)] font-semibold text-[var(--look-accent)] hover:bg-[var(--look-accent-bg)]",
                )}
                data-testid={page.testId}
                aria-current={isActive ? "page" : undefined}
              >
                {page.label}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

/** The version and how long Hassette has been up, with the theme switch. */
function SidebarFooter() {
  const systemVersion = useAppStore((s) => s.systemVersion);
  const uptime = useUptimeSeconds();
  const showUptime = uptime !== null && Number.isFinite(uptime);

  return (
    <div className="flex items-center justify-between gap-2 px-2" data-testid="sidebar-footer">
      <span className="min-w-0 text-xs text-[var(--look-ink-dim)]" data-testid="server-version">
        {systemVersion !== null && <span className="block break-all">Version {systemVersion}</span>}
        {showUptime && <span className="block">Up {formatUptime(uptime)}</span>}
      </span>
      <ThemeToggle />
    </div>
  );
}

/** On a phone the sidebar is a header: the pages open from a menu button, and "Jump to" is a search icon. */
function PhoneHeader({ onOpenJump, mainContentId }: SidebarProps) {
  const [location] = useLocation();
  const [open, setOpen] = useState(false);
  const navigated = useRef(false);

  // Covers a link in the menu and the browser's Back and Forward. The path alone: a page rewriting its own query
  // string shouldn't close the menu.
  useEffect(() => {
    setOpen((wasOpen) => {
      if (wasOpen) navigated.current = true;
      return false;
    });
  }, [location]);

  // The link to the current page changes no path, so it has to close the menu itself.
  const closeForNavigation = () => {
    navigated.current = true;
    setOpen(false);
  };

  return (
    <header
      className="sticky top-0 z-[var(--z-top-bar-layer)] flex items-center gap-1 border-b border-[var(--look-line-page)] bg-[var(--look-sidebar)] py-1 pr-1.5 pl-1"
      data-testid="sidebar"
    >
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <Button variant="ghost" size="icon" touch aria-label="Menu" data-testid="hamburger">
            <MenuIcon className="size-[22px]" aria-hidden="true" />
          </Button>
        </PopoverTrigger>
        <PopoverContent
          align="start"
          sideOffset={5}
          className="z-[var(--z-dialog-layer)] flex max-h-(--radix-popover-content-available-height) w-screen flex-col gap-2 overflow-y-auto rounded-none border-x-0 bg-[var(--look-sidebar)] p-2"
          data-testid="mobile-menu"
          onCloseAutoFocus={(event) => {
            if (!navigated.current) return;
            navigated.current = false;
            event.preventDefault();
            document.getElementById(mainContentId)?.focus();
          }}
        >
          <NavLinks onPick={closeForNavigation} />
          <TelemetryIndicators />
          <SidebarFooter />
        </PopoverContent>
      </Popover>
      <Brand />
      <ConnectionIndicator className="ml-auto" />
      <Button variant="ghost" size="icon" touch aria-label="Jump to" data-testid="jump-to-icon" onClick={onOpenJump}>
        <SearchIcon className="size-[22px]" aria-hidden="true" />
      </Button>
    </header>
  );
}

/** The pages, and whether Hassette is connected. A column beside the content, or a header above it on a phone. */
export function Sidebar(props: SidebarProps) {
  const isPhone = useMediaQuery(BREAKPOINT_SIDEBAR);

  if (isPhone) return <PhoneHeader {...props} />;

  return (
    <aside
      className="sticky top-0 flex h-dvh flex-col gap-0.5 self-start overflow-y-auto border-r border-[var(--look-line-page)] bg-[var(--look-sidebar)] px-3.5 py-5 text-[15px]"
      data-testid="sidebar"
    >
      <div className="pb-3.5">
        <Brand />
      </div>
      <NavLinks />
      <ConnectionIndicator className="mt-7" />
      <TelemetryIndicators />
      <div className="mt-auto pt-4">
        <SidebarFooter />
      </div>
    </aside>
  );
}
