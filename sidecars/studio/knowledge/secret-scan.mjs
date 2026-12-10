/**
 * Compact credential detector for content leaving the workspace (e.g. Knowledge Catalog pushes).
 *
 * Patterns target high-signal credential shapes; generic `password=`/`secret=`/`token=` assignments
 * only match long mixed-character values that are not `$VAR`, `<placeholder>`, or `{{template}}` references.
 */

export const SECRET_PATTERNS = Object.freeze([
  ["aws-access-key-id", /\b(?:AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{16}\b/],
  ["private-key-block", /-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----/],
  ["gcp-service-account-key", /\\?"private_key(?:_id)?\\?"\s*:\s*\\?"(?:-----BEGIN|[0-9a-f]{40}\\?")/],
  ["github-token", /\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})/],
  ["slack-token", /\bxox[baprs]-[A-Za-z0-9-]{10,}/],
  ["google-api-key", /\bAIza[0-9A-Za-z_-]{35}/],
  ["jwt", /\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}/],
  ["bearer-token", /\bBearer\s+(?=[A-Za-z0-9._~+/-]*\d)(?=[A-Za-z0-9._~+/-]*[A-Za-z])[A-Za-z0-9._~+/-]{24,}=*/],
  [
    "credential-assignment",
    /\b(?:password|passwd|pwd|secret|client_secret|token|access_token|refresh_token|auth_token|api_key|apikey|access_key|secret_key)\b\\?["']?\s*[:=]\s*\\?["']?(?=[^\s"'`\\]*\d)(?=[^\s"'`\\]*[A-Za-z])[^\s"'`\\$<>{}()%]{16,}(?=$|[\s"'`\\,;)\]}])/i,
  ],
]);

/**
 * Return the name of the first credential pattern found in `text`, or `null`.
 *
 * @param {unknown} text
 * @returns {string | null}
 */
export function findSecretPattern(text) {
  const haystack = typeof text === "string" ? text : JSON.stringify(text ?? "");
  for (const [name, re] of SECRET_PATTERNS) {
    if (re.test(haystack)) return name;
  }
  return null;
}

/**
 * Throw when any field contains a credential-like value. Fails closed: scanner errors also throw.
 * Messages name the label, field, and pattern — never the matched value.
 *
 * @param {string} label
 * @param {Array<[string, unknown]>} fields
 */
export function assertNoSecrets(label, fields) {
  for (const [field, value] of fields) {
    if (value === undefined || value === null || value === "") continue;
    let hit;
    try {
      hit = findSecretPattern(value);
    } catch (err) {
      throw new Error(`${label}: secret scan failed on ${field} (${err instanceof Error ? err.message : String(err)})`);
    }
    if (hit) {
      throw new Error(`${label}: possible credential (${hit}) in ${field}; remove it or exclude the file before publishing`);
    }
  }
}
