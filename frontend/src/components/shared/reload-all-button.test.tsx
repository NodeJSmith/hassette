import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";

import { ReloadAllButton } from "./reload-all-button";

vi.mock("@/utils/reload-all", () => ({ reloadAllWithToast: vi.fn() }));
const { reloadAllWithToast } = vi.mocked(await import("@/utils/reload-all"));

beforeEach(() => {
  vi.clearAllMocks();
});

it("asks first, and does nothing on cancel", async () => {
  const user = userEvent.setup();
  render(<ReloadAllButton />);

  await user.click(screen.getByTestId("btn-reload-all"));
  await user.click(await screen.findByText("Cancel"));

  expect(reloadAllWithToast).not.toHaveBeenCalled();
});

it("reloads once confirmed, and stays disabled until it ends", async () => {
  let finish = () => {};
  reloadAllWithToast.mockReturnValue(new Promise<void>((resolve) => (finish = resolve)));
  const user = userEvent.setup();
  render(<ReloadAllButton />);

  await user.click(screen.getByTestId("btn-reload-all"));
  await user.click(await screen.findByTestId("confirm-reload-all"));

  expect(reloadAllWithToast).toHaveBeenCalledOnce();
  expect(screen.getByTestId<HTMLButtonElement>("btn-reload-all").disabled).toBe(true);
  finish();
  await vi.waitFor(() => expect(screen.getByTestId<HTMLButtonElement>("btn-reload-all").disabled).toBe(false));
});
