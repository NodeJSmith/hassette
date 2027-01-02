import { Link } from "wouter";

import { type LogsAround, logsAroundPath } from "@/utils/app-routes";

import { TEXT_LINK_CLASS } from "./text-link";

/** Opens Logs at a moment: every app's lines a few minutes either side. */
export function LogsAroundLink(props: LogsAround) {
  return (
    <Link href={logsAroundPath(props)} className={TEXT_LINK_CLASS} data-testid="logs-around">
      Logs around this time
    </Link>
  );
}
