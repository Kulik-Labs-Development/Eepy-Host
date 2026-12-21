'use client';

// MCP Connection Wizard - renders a dynamic form from the template's config_schema,
// submits credentials to the backend (where they are Fernet-encrypted), and reports
// success with the unified proxy URL. Credentials never leave this component except
// in the single encrypted-at-rest register call.

import { useState } from 'react';
import { X, KeyRound, Eye, EyeOff, Loader2, CheckCircle2, ShieldCheck, ChevronDown } from 'lucide-react';
import { getApiUrl } from '@/lib/api';
import Alert from '@/src/components/Alert';
import { useModalPhase } from '@/src/components/Reveal';

export interface SchemaProperty {
  type?: string;
  label?: string;
  placeholder?: string;
  help?: string;
  required?: boolean;
  /** type "select" only: the dropdown options (first = the default). */
  options?: { value: string; label: string }[];
}

export interface TemplateSchema {
  properties?: Record<string, SchemaProperty>;
  required?: string[];
}

interface Props {
  templateId: string;
  templateName: string;
  schema: TemplateSchema | undefined;
  authMode?: string | null;
  /** Edit mode: prefill non-secret fields, and empty fields keep the stored value. */
  isEdit?: boolean;
  /** Non-secret credential values to prefill the form with (edit mode). */
  initialValues?: Record<string, string>;
  /** Multi-instance: the instance key this wizard writes (null = the primary
   *  instance). OMITTED = the plain connect flow (the MCP Library cards), which
   *  registers the primary instance and shows no instance fields. */
  instanceKey?: string | null;
  /** Multi-instance edit: the instance's current label (prefills the field). */
  instanceLabel?: string;
  /** Instance-CREATE mode (the section's "New instance" button): the wizard
   *  collects a NEW instance key (editable - the same alphabet the server
   *  enforces), a label and the schema fields, and registers that new
   *  instance. Separate from instanceMode: EDIT keeps the key read-only. */
  createMode?: boolean;
  /** The template's internet-exposure notice (lifted out of its seeded
   *  description by exposureNotice()): rendered as an alert card above the
   *  fields, because this is where the user commits to the connection.
   *  null/absent = the template carries no notice. */
  notice?: string | null;
  onSuccess: (result: { configId: number; proxyUrl: string }) => void;
  onClose: () => void;
}

// The instance-key alphabet the server enforces at register (422 on anything
// else): lowercase letters, numbers and hyphens, max 32. The client validates
// the same rule so the user sees the problem before the round trip.
const INSTANCE_KEY_RE = /^[a-z0-9-]{1,32}$/;

export default function MCPConnectionWizard({ templateId, templateName, schema, authMode, isEdit, initialValues, instanceKey, instanceLabel, createMode, notice, onSuccess, onClose }: Props) {
  const [formData, setFormData] = useState<Record<string, string>>(initialValues || {});
  const [label, setLabel] = useState(instanceLabel || '');
  // Instance mode = a specific instance is targeted (edit from a card). The
  // library's Connect flow leaves it undefined and behaves exactly as before.
  const instanceMode = instanceKey !== undefined;
  // Create mode = a NEW keyed instance is being born (the "New instance"
  // button): the key is editable here (it cannot be changed after connecting).
  const [newInstanceKey, setNewInstanceKey] = useState('');
  const proxyUrlFor = () => {
    const key = createMode ? newInstanceKey.trim().toLowerCase() : instanceKey;
    return key ? `/api/mcp/proxy/${templateId}/inst/${key}` : `/api/mcp/proxy/${templateId}`;
  };
  const [showPasswords, setShowPasswords] = useState<Record<string, boolean>>({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [oauthDone, setOauthDone] = useState(false);

  // Modal view enter/exit (300ms in / 240ms out, ANIMATION standard). The
  // busy buttons keep their in-button spinners (the standard covers content
  // loading, not in-button busy states).
  const { phase, handleClose } = useModalPhase();

  const properties = schema?.properties || {};
  const required = new Set(schema?.required || Object.keys(properties).filter((k) => properties[k].required));
  const hasFields = Object.keys(properties).length > 0;

  const isPassword = (key: string) => properties[key]?.type === 'password';
  const isBoolean = (key: string) => properties[key]?.type === 'boolean';
  const isSelect = (key: string) => properties[key]?.type === 'select';

  // The instance identity block. EDIT (instanceMode): the label is editable,
  // the KEY is locked - it is part of the proxy URL and the MCP tool names an
  // agent may already be using, so renaming it means reconnecting. CREATE
  // (createMode): the key is EDITABLE - this is where a second row is born.
  const renderInstanceFields = () =>
    !instanceMode && !createMode ? null : (
      <div className="space-y-4">
        <div>
          <label className="label-pixel">Instance label</label>
          <input
            type="text"
            className="input-pixel"
            value={label}
            placeholder="e.g. Prod (ep20)"
            onChange={(e) => setLabel(e.target.value)}
          />
        </div>
        <div>
          <label className="label-pixel">Instance key</label>
          {createMode ? (
            <>
              <input
                type="text"
                className="input-pixel"
                value={newInstanceKey}
                placeholder="e.g. homelab"
                onChange={(e) => setNewInstanceKey(e.target.value)}
                autoComplete="off"
                spellCheck={false}
              />
              <p className="text-xs text-ink-dim mt-1.5 font-body">
                1-32 characters: lowercase letters, numbers and hyphens. The key becomes part of
                your proxy URL and MCP tool names and cannot be changed after connecting.
              </p>
            </>
          ) : (
            <>
              <input type="text" className="input-pixel" value={instanceKey || 'primary'} readOnly />
              <p className="text-xs text-ink-dim mt-1.5 font-body">
                {instanceKey
                  ? 'The instance key cannot be changed after connecting (it is part of your proxy URL) — disconnect and connect again to change it.'
                  : 'This is the primary instance of the integration, so it keeps the plain /proxy/{template}/... URL.'}
              </p>
            </>
          )}
        </div>
      </div>
    );

  // The schema-driven field list (shared by the plain form and the
  // OAuth-with-fields flow, e.g. a per-tenant client ID field).
  // F2: the HTML `required` attribute is dropped in EDIT mode - a blank field
  // means "keep the stored value" there (the server merges over the stored
  // creds), and the client preflight already skips required in edit; keeping
  // the attribute only produced a dead browser validation bubble.
  const renderFields = () => (
    <div className="space-y-4">
      {Object.entries(properties).map(([key, prop]) => (
        <div key={key}>
          <label className="label-pixel flex items-center gap-2">
            {prop.label || key}
            {required.has(key) && <span className="w-2 h-2 bg-eepy-ember inline-block" title="Required" />}
          </label>
          {isBoolean(key) ? (
            <label className="flex items-center gap-2 text-sm font-body text-ink-soft cursor-pointer mt-1">
              <input
                type="checkbox"
                checked={formData[key] === 'true'}
                onChange={(e) => setField(key, e.target.checked ? 'true' : 'false')}
                className="h-4 w-4 accent-eepy-blush"
              />
              {formData[key] === 'true' ? 'Enabled' : 'Disabled'}
            </label>
          ) : isSelect(key) ? (
            // type "select" (12-20, the Steam store region / language
            // dropdowns): a fixed option list so a setup never needs a
            // guess. An EDIT-mode value that is not in the list keeps the
            // stored value (the select just renders its first option until
            // the user re-picks).
            <div className="relative">
              <KeyRound size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim pointer-events-none" />
              <select
                required={!isEdit && required.has(key)}
                value={formData[key] || ''}
                onChange={(e) => setField(key, e.target.value)}
                className="input-pixel pl-9 pr-8 appearance-none w-full"
              >
                {(prop.options || []).map((opt) => (
                  <option key={opt.value || `__${opt.label}`} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
              <ChevronDown size={15} className="absolute right-3 top-1/2 -translate-y-1/2 text-ink-dim pointer-events-none" />
            </div>
          ) : (
          <div className="relative">
            <KeyRound size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim" />
            <input
              type={isPassword(key) && !showPasswords[key] ? 'password' : 'text'}
              required={!isEdit && required.has(key)}
              placeholder={prop.placeholder || key}
              value={formData[key] || ''}
              onChange={(e) => setField(key, e.target.value)}
              className="input-pixel pl-9 pr-10"
            />
            {isPassword(key) && (
              <button
                type="button"
                onClick={() => toggleVisibility(key)}
                className="absolute right-3 top-1/2 -translate-y-1/2 text-ink-dim hover:text-eepy-blush"
                aria-label={showPasswords[key] ? 'Hide value' : 'Show value'}
              >
                {showPasswords[key] ? <EyeOff size={15} /> : <Eye size={15} />}
              </button>
            )}
          </div>
          )}
          {prop.help && <p className="text-xs text-ink-dim mt-1.5 font-body whitespace-pre-line">{prop.help}</p>}
        </div>
      ))}
    </div>
  );

  const setField = (field: string, value: string) =>
    setFormData((prev) => ({ ...prev, [field]: value }));

  const toggleVisibility = (field: string) =>
    setShowPasswords((prev) => ({ ...prev, [field]: !prev[field] }));

  // OAuth login mode (hosted remote MCP, e.g. Uber): no API key to type —
  // the user logs in at the provider and the callback stores the tokens.
  const authedFetch = (path: string, init?: RequestInit) => {
    const token = typeof window !== 'undefined' ? localStorage.getItem('eepy_token') : null;
    return fetch(`${getApiUrl()}${path}`, {
      ...init,
      headers: { ...(token ? { Authorization: `Bearer ${token}` } : {}), ...(init?.headers || {}) },
    });
  };

  // The instance this wizard writes: create mode's editable key, edit mode's
  // locked key, undefined for the plain library connect flow (the primary).
  const targetInstanceKey = createMode ? newInstanceKey.trim().toLowerCase() : instanceKey;
  const instanceScoped = instanceMode || createMode;

  // F19: the OAuth login is INSTANCE-SCOPED. The provider redirect carries no
  // session, so the instance key rides the signed state (?instance= on the
  // authorize route) and the callback writes THAT row - otherwise a "New
  // instance" login would repoint the existing connection at the new account.
  const startOAuth = async () => {
    setLoading(true);
    setError('');
    try {
      const scoped = targetInstanceKey ? `?instance=${encodeURIComponent(targetInstanceKey)}` : '';
      const res = await authedFetch(`/api/mcp/config/${templateId}/oauth/authorize${scoped}`,
        { method: 'POST' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || `Backend returned ${res.status}`);
      }
      window.open(data.url, '_blank', 'noopener');
      setOauthDone(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  };

  const checkConnection = async () => {
    setLoading(true);
    setError('');
    try {
      const res = await authedFetch('/api/mcp/config/list');
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || `Backend returned ${res.status}`);
      }
      const rows: { id: number; template_name?: string; instance_key?: string | null }[] =
        Array.isArray(data) ? data : data.configs || [];
      const row = instanceScoped
        ? rows.find((c) => c.template_name === templateId
          && (c.instance_key || null) === (targetInstanceKey || null))
        : rows.find((c) => c.template_name === templateId);
      if (!row) {
        throw new Error('Connection not found — finish the login in the opened tab, then try again.');
      }
      onSuccess({ configId: row.id, proxyUrl: proxyUrlFor() });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoading(true);
    setError('');

    // Client-side preflight: required fields populated. In edit mode an
    // empty field means "keep the stored value", so required is not enforced.
    const missing = Array.from(required).filter((f) => !formData[f]?.trim() && !isEdit);
    if (missing.length > 0) {
      setError(`Missing required fields: ${missing.join(', ')}`);
      setLoading(false);
      return;
    }

    // Create mode: the NEW instance key is validated against the same alphabet
    // the server enforces at register (422 on anything else), so the user sees
    // the problem before the round trip.
    if (createMode && !INSTANCE_KEY_RE.test(newInstanceKey.trim().toLowerCase())) {
      setError('Instance key must be 1-32 characters using lowercase letters, numbers and hyphens only.');
      setLoading(false);
      return;
    }

    try {
      const token = typeof window !== 'undefined' ? localStorage.getItem('eepy_token') : null;
      const res = await fetch(`${getApiUrl()}/api/mcp/config/register`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({
          template_id: templateId,
          // Instance mode upserts THAT instance's row (blank label keeps the
          // stored one); create mode registers the NEW keyed instance. The
          // plain connect flow omits display_name entirely: the backend
          // upsert keeps the stored label when it is absent/blank, and a
          // fresh primary row falls back to the template name on the cards.
          display_name: instanceScoped ? label.trim() || undefined : undefined,
          ...(instanceScoped
            ? {
                instance_key: createMode ? targetInstanceKey : (instanceKey || ''),
                name_display: label.trim() || undefined,
              }
            : {}),
          credentials_json: formData,
        }),
      });

      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || `Backend returned ${res.status}`);
      }

      if (authMode === 'oauth') {
        // OAuth template with config fields: the register saved them,
        // so just open the provider login now.
        await startOAuth();
        return;
      }
      onSuccess({ configId: data.id, proxyUrl: data.proxy_url || proxyUrlFor() });
    } catch (err) {
      // Error strings from the backend are safe (no secrets in them by design).
      setError(err instanceof Error ? err.message : String(err));
      setLoading(false);
    }
  };

  return (
    <div className={`fixed inset-0 bg-night-deep/80 flex items-end sm:items-center justify-center sm:p-4 z-[999] backdrop-blur-sm modal-veil-${phase}`}>
      <div className={`panel pixel-caps border-eepy-blush/70 p-4 sm:p-6 max-w-md w-full relative shadow-pixel-lg max-h-[92vh] overflow-y-auto [--cap:theme('colors.eepy.pink')] vt-modal-${phase}`}>
        <header className="flex items-center justify-between mb-6 pb-4 border-b-2 border-night-line gap-3">
          <div className="min-w-0">
            <h2 className="font-pixel font-bold text-base sm:text-lg flex items-center gap-2 text-ink">
              <ShieldCheck className="text-eepy-sage" size={18} shrink-0 />
              <span className="truncate">
                {createMode ? 'New instance' : isEdit ? 'Edit' : 'Connect'}: {templateName}
              </span>
            </h2>
            <p className="text-xs text-ink-dim mt-1.5 font-body">
              {isEdit
                ? 'Leave a field blank to keep its current value. Secrets are never shown — leave password fields blank to keep them.'
                : 'Credentials are encrypted at rest (Fernet) on the server.'}
            </p>
          </div>
          <button onClick={() => handleClose(onClose)} className="btn-icon shrink-0" aria-label="Close">
            <X size={16} />
          </button>
        </header>

        {notice && (
          <Alert tone="warning" className="mb-4 sm:mb-6">
            {notice}
          </Alert>
        )}

        {authMode === 'oauth' ? (
          <div className="space-y-4 mb-6">
            <p className="text-xs text-ink-dim font-body leading-relaxed">
              {hasFields
                ? `Enter your tenant details below, then you'll be redirected to log in with ${templateName}.`
                : createMode
                  ? `Name the new instance below, then you'll be redirected to log in with ${templateName}. Its tokens are stored against THAT instance.`
                  : `You'll be redirected to log in with ${templateName}. No API key to enter.`}{' '}
              Your tokens are stored encrypted and refresh automatically.
            </p>
            {/* F19: the form is gated on hasFields OR createMode - a
                no-schema OAuth template still has to collect the NEW instance
                key + label, otherwise "New instance" silently re-logged the
                primary and did nothing. */}
            {(hasFields || createMode) && !oauthDone && (
              <form id="mcp-cred-form" onSubmit={handleSubmit} className="space-y-4">
                {renderInstanceFields()}
                {renderFields()}
                <button type="submit" disabled={loading} className="btn btn-blush w-full py-3">
                  {loading ? (
                    <><Loader2 size={16} className="animate-spin" /> Saving &amp; opening login...</>
                  ) : (
                    <><ShieldCheck size={16} />{' '}
                    {createMode ? 'Create instance & open login' : `Save & open ${templateName} login`}</>
                  )}
                </button>
              </form>
            )}
            {error && (
              <p className="text-sm text-eepy-ember mb-0 bg-eepy-ember/10 border-l-4 border-eepy-ember p-3 font-body">
                {error}
              </p>
            )}
            {oauthDone ? (
              <button type="button" onClick={checkConnection} disabled={loading} className="btn btn-blush w-full py-3">
                {loading ? (
                  <><Loader2 size={16} className="animate-spin" /> Checking...</>
                ) : (
                  <><CheckCircle2 size={16} /> I finished logging in</>
                )}
              </button>
            ) : (
              !hasFields && !createMode && (
                <button type="button" onClick={startOAuth} disabled={loading} className="btn btn-blush w-full py-3">
                  {loading ? (
                    <><Loader2 size={16} className="animate-spin" /> Opening login...</>
                  ) : (
                    <><ShieldCheck size={16} /> Log in with {templateName}</>
                  )}
                </button>
              )
            )}
          </div>
        ) : (
        <form onSubmit={handleSubmit}>
          <div className="space-y-4 mb-6">
            {renderInstanceFields()}
            {renderFields()}
          </div>

          {error && (
            <p className="text-sm text-eepy-ember mb-4 bg-eepy-ember/10 border-l-4 border-eepy-ember p-3 font-body">
              {error}
            </p>
          )}

          <button
            type="submit"
            disabled={loading}
            className="btn btn-blush w-full py-3"
          >
            {loading ? (
              <>
                <Loader2 size={16} className="animate-spin" /> Encrypting &amp; saving...
              </>
            ) : error ? (
              'Retry Connection'
            ) : createMode ? (
              <>
                <CheckCircle2 size={16} /> Create Instance
              </>
            ) : isEdit ? (
              <>
                <CheckCircle2 size={16} /> Save Changes
              </>
            ) : (
              <>
                <CheckCircle2 size={16} /> Connect &amp; Encrypt Credentials
              </>
            )}
          </button>
        </form>
        )}
      </div>
    </div>
  );
}
