import { describe, expect, it } from "vitest";

import openapi from "../../openapi.json";
import { USERNAME_INPUT } from "../components/shared/form-field";
import { MIN_PASSWORD_LENGTH } from "../components/shared/new-password-fields";
import { MAX_TOKEN_NAME_LENGTH } from "../pages/account-tokens";

const { PasswordChangeRequest, CreateTokenRequest, SetupRequest } = openapi.components.schemas;

describe("account form limits", () => {
  it("match the server's", () => {
    expect(MIN_PASSWORD_LENGTH).toBe(PasswordChangeRequest.properties.new_password.minLength);
    expect(MAX_TOKEN_NAME_LENGTH).toBe(CreateTokenRequest.properties.name.maxLength);
    expect(USERNAME_INPUT.maxLength).toBe(SetupRequest.properties.username.maxLength);
  });
});
