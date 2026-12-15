#!/bin/sh
# eepy-sidecar entrypoint for the TrueNAS MCP sidecar image.
#
# The upstream server reads ONE json config naming its TrueNAS systems (see
# packages/server/src/config.ts in the submodule). The sidecar generates that
# file here, from the values on the users library card, on every spawn, and
# then execs whatever CMD it was given (the supergateway stdio->streamable-HTTP
# adapter). Nothing is baked into the image and nothing persists, so a reaped
# sidecar simply regenerates the file from the same env.
#
# This script owns NO tool logic - the catalog, the plan/confirm safety model
# and every handler stay upstream. It only maps card fields onto upstream
# config knobs, which is the whole of what this integration maintains.
#
# Two upstream rules are enforced here rather than left to the card:
#   - readOnly is the DEFAULT. Mutating tools are left out of the tool list and
#     refused if called unless the card explicitly opts into writes. An unset,
#     blank or misspelled knob therefore still means read-only.
#   - a system cannot set both tlsFingerprint and allowSelfSigned (upstream
#     refuses the config). The fingerprint wins; allowSelfSigned is only
#     emitted when no fingerprint was given.
#
# The API key is deliberately NOT written here: the generated system entry
# names the environment variable (apiKeyEnv) that holds it, which is upstreams
# own recommended posture for a config file on a disk others can read. The key
# stays in the sidecar process env, injected by the Eepy bridge from the
# users encrypted credential, and is never echoed by this script.
set -eu

export TRUENAS_MCP_CONFIG="${TRUENAS_MCP_CONFIG:-/config/config.json}"

node -e '
const { chmodSync, mkdirSync, writeFileSync } = require("node:fs");
const { dirname } = require("node:path");

const env = process.env;
const required = [
  "TRUENAS_SYSTEM_NAME",
  "TRUENAS_HOST",
  "TRUENAS_USERNAME",
  "TRUENAS_API_KEY",
];
const missing = required.filter((name) => !env[name]);
if (missing.length > 0) {
  // Names only - never values, since TRUENAS_API_KEY is one of them.
  console.error("eepy-truenas: sidecar env is missing: " + missing.join(", "));
  console.error("eepy-truenas: connect the TrueNAS card in the Eepy library so these are supplied.");
  process.exit(1);
}

// Read-only unless the card explicitly asks for writes (see header).
const readOnly = env["TRUENAS_MCP_ALLOW_WRITES"] !== "true";

const fingerprint = env["TRUENAS_TLS_FINGERPRINT"];
const allowSelfSigned = env["TRUENAS_ALLOW_SELF_SIGNED"] === "true";

const system = {
  name: env["TRUENAS_SYSTEM_NAME"],
  host: env["TRUENAS_HOST"],
  username: env["TRUENAS_USERNAME"],
  // Upstream reads the key from this variable at startup.
  apiKeyEnv: "TRUENAS_API_KEY",
};
if (fingerprint) {
  system.tlsFingerprint = fingerprint;
} else if (allowSelfSigned) {
  // Only when no fingerprint: upstream refuses a system that sets both.
  system.allowSelfSigned = true;
}

const config = { systems: [system] };
if (readOnly) {
  config.readOnly = true;
}

const path = env["TRUENAS_MCP_CONFIG"];
mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
writeFileSync(path, JSON.stringify(config, null, 2) + "\n", { mode: 0o600 });
// writeFileSync applies the mode only when it creates the file; set it
// explicitly so an existing file is tightened too (upstream does the same).
chmodSync(path, 0o600);

console.error(
  "eepy-truenas: wrote " + path + " (system=" + system.name +
  ", read-only=" + readOnly + ", tls=" +
  (fingerprint ? "pinned" : allowSelfSigned ? "self-signed accepted" : "verified as usual") + ")"
);
'

exec "$@"