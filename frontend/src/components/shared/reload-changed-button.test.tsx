import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

import { ReloadChangedButton } from "./reload-changed-button";

vi.mock("@/utils/reload", () => ({ reloadChangedWithToast: vi.fn() }));
const { reloadChangedWithToast } = vi.mocked(await import("@/utils/reload"));

it("reloads without asking, and stays disabled until it ends", async () => {
  let finish = () => {};
  reloadChangedWithToast.mockReturnValue(new Promise<void>((resolve) => (finish = resolve)));
  const user = userEvent.setup();
  render(<ReloadChangedButton />);

  await user.click(screen.getByTestId("btn-reload-changed"));

  expect(reloadChangedWithToast).toHaveBeenCalledOnce();
  expect(screen.getByTestId<HTMLButtonElement>("btn-reload-changed").disabled).toBe(true);
  finish();
  await vi.waitFor(() => expect(screen.getByTestId<HTMLButtonElement>("btn-reload-changed").disabled).toBe(false));
});
