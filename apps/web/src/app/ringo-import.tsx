"use client";

import { useMemo, useRef, useState } from "react";
import { ArrowLeft, Check, ClipboardPaste, FileSpreadsheet, Loader2, Sheet, Upload, X } from "lucide-react";
import { ringoApi } from "./ringo-auth";

type Preview = {
  headers: string[];
  rows: string[][];
  mapping: Record<string, string>;
  total_rows: number;
  truncated: boolean;
  source_label: string;
  fields: Record<string, string>;
};

type ImportResult = {
  campaign_id: number;
  campaign_name: string;
  rows: number;
  companies: number;
  created: number;
  merged: number;
  people_added: number;
  skipped_rows: number;
};

type Source = "file" | "paste" | "gsheet";

const FIELD_ORDER = [
  "company_name", "website", "full_name", "first_name", "last_name", "title", "email", "email_status", "phone",
  "linkedin_url", "company_linkedin", "industry", "city", "region", "country", "address", "employees", "revenue", "notes",
];
const KEY_FIELDS = new Set(["company_name", "website", "full_name", "first_name", "last_name", "title", "email"]);

function readFile(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error("Could not read that file."));
    reader.readAsDataURL(file);
  });
}

export function ImportLeadsModal({
  campaigns,
  activeCampaignId,
  onClose,
  onImported,
}: {
  campaigns: { id: number; name: string }[];
  activeCampaignId: number | null;
  onClose: () => void;
  onImported: (campaignId: number) => void;
}) {
  const [source, setSource] = useState<Source>("file");
  const [file, setFile] = useState<File | null>(null);
  const [pasted, setPasted] = useState("");
  const [sheetUrl, setSheetUrl] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [target, setTarget] = useState<string>(activeCampaignId ? String(activeCampaignId) : campaigns[0] ? String(campaigns[0].id) : "new");
  const [newName, setNewName] = useState("");
  const [newIndustry, setNewIndustry] = useState("");
  const [newLocation, setNewLocation] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<ImportResult | null>(null);
  const [dragging, setDragging] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);

  const ready = source === "file" ? !!file : source === "paste" ? pasted.trim().length > 0 : sheetUrl.trim().length > 0;

  async function loadPreview() {
    setBusy(true);
    setError("");
    try {
      const body: Record<string, string> = { kind: source };
      if (source === "file" && file) {
        body.content_base64 = await readFile(file);
        body.filename = file.name;
      } else if (source === "paste") {
        body.text = pasted;
      } else {
        body.url = sheetUrl.trim();
      }
      const data = await ringoApi<Preview>("/imports/preview", { method: "POST", body: JSON.stringify(body) });
      setPreview(data);
      setMapping(data.mapping);
      if (!newName) setNewName(data.source_label.replace(/\.(csv|xlsx|tsv|txt)$/i, "").slice(0, 60));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not read the leads.");
    } finally {
      setBusy(false);
    }
  }

  async function runImport() {
    if (!preview) return;
    setBusy(true);
    setError("");
    try {
      const body = {
        campaign_id: target === "new" ? null : Number(target),
        new_campaign: target === "new" ? { name: newName.trim(), industry: newIndustry.trim() || null, location: newLocation.trim() || null } : null,
        headers: preview.headers,
        rows: preview.rows,
        mapping: Object.fromEntries(Object.entries(mapping).filter(([, header]) => header)),
        source_label: preview.source_label,
      };
      const data = await ringoApi<ImportResult>("/imports/commit", { method: "POST", body: JSON.stringify(body) });
      setResult(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Import failed.");
    } finally {
      setBusy(false);
    }
  }

  const mappedColumns = useMemo(() => {
    if (!preview) return [] as { field: string; index: number }[];
    return FIELD_ORDER.filter((field) => mapping[field])
      .map((field) => ({ field, index: preview.headers.indexOf(mapping[field]) }))
      .filter((item) => item.index >= 0);
  }, [preview, mapping]);

  const canImport = !!preview && ["company_name", "website", "email"].some((field) => mapping[field])
    && (target !== "new" || newName.trim().length > 0);
  const step = result ? 3 : preview ? 2 : 1;

  return (
    <div className="sg-modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget && !busy) onClose(); }}>
      <div className="sg-modal ob-import" role="dialog" aria-modal="true" aria-label="Import leads">
        <header>
          <div>
            <h3>Import leads</h3>
            <div className="ob-steps">
              {["Choose source", "Match columns", "Done"].map((label, index) => (
                <span key={label} className={step === index + 1 ? "on" : step > index + 1 ? "done" : ""}>
                  <i>{step > index + 1 ? <Check size={11} /> : index + 1}</i>{label}
                </span>
              ))}
            </div>
          </div>
          <button type="button" className="icon-button" aria-label="Close" onClick={onClose} disabled={busy}><X size={18} /></button>
        </header>

        {error && <div className="sg-banner bad">{error}</div>}

        {step === 1 && (
          <div className="ob-body">
            <div className="sg-tabs ob-source-tabs">
              <button type="button" className={source === "file" ? "on" : ""} onClick={() => setSource("file")}><FileSpreadsheet size={14} /> CSV / Excel file</button>
              <button type="button" className={source === "paste" ? "on" : ""} onClick={() => setSource("paste")}><ClipboardPaste size={14} /> Paste rows</button>
              <button type="button" className={source === "gsheet" ? "on" : ""} onClick={() => setSource("gsheet")}><Sheet size={14} /> Google Sheets</button>
            </div>
            {source === "file" && (
              <button
                type="button"
                className={`ob-drop ${dragging ? "drag" : ""} ${file ? "has" : ""}`}
                onClick={() => fileInput.current?.click()}
                onDragOver={(event) => { event.preventDefault(); setDragging(true); }}
                onDragLeave={() => setDragging(false)}
                onDrop={(event) => { event.preventDefault(); setDragging(false); const dropped = event.dataTransfer.files?.[0]; if (dropped) setFile(dropped); }}
              >
                <Upload size={26} />
                <b>{file ? file.name : "Drop a file here or click to choose"}</b>
                <small>{file ? `${Math.max(1, Math.round(file.size / 1024))} KB · click to change` : "CSV or Excel (.xlsx), e.g. exports from Apollo, Sales Navigator tools, Clay or your own sheet. Up to 5,000 rows."}</small>
                <input ref={fileInput} type="file" accept=".csv,.tsv,.txt,.xlsx,.xlsm" hidden onChange={(event) => setFile(event.target.files?.[0] || null)} />
              </button>
            )}
            {source === "paste" && (
              <label className="sg-field">
                <span>Copy rows from Excel / Google Sheets (include the header row) and paste here</span>
                <textarea rows={9} value={pasted} onChange={(event) => setPasted(event.target.value)} placeholder={"Company\tWebsite\tName\tTitle\tEmail\nCoolBreeze HVAC\tcoolbreeze.com\tDana Reyes\tOwner\tdana@coolbreeze.com"} />
              </label>
            )}
            {source === "gsheet" && (
              <label className="sg-field">
                <span>Google Sheets link (Share → General access → “Anyone with the link” can view)</span>
                <input value={sheetUrl} onChange={(event) => setSheetUrl(event.target.value)} placeholder="https://docs.google.com/spreadsheets/d/…/edit#gid=0" />
                <small className="sg-hint">The first tab (or the tab in the link) is imported. Private sheets can&apos;t be read.</small>
              </label>
            )}
            <footer>
              <button type="button" className="button button-secondary" onClick={onClose}>Cancel</button>
              <button type="button" className="button button-primary" disabled={!ready || busy} onClick={() => void loadPreview()}>
                {busy ? <Loader2 size={16} className="spin" /> : <FileSpreadsheet size={16} />} {busy ? "Reading…" : "Next: match columns"}
              </button>
            </footer>
          </div>
        )}

        {step === 2 && preview && (
          <div className="ob-body">
            <p className="ob-lead">
              Found <b>{preview.total_rows.toLocaleString()}</b> row{preview.total_rows === 1 ? "" : "s"} in <b>{preview.source_label}</b>
              {preview.truncated && <> (the first 5,000 will be imported)</>}. RINGO guessed the columns below; fix any that are wrong.
            </p>
            <div className="ob-target">
              <label className="sg-field">
                <span>Import into</span>
                <select value={target} onChange={(event) => setTarget(event.target.value)}>
                  {campaigns.map((campaign) => <option key={campaign.id} value={campaign.id}>{campaign.name}</option>)}
                  <option value="new">+ New campaign…</option>
                </select>
              </label>
              {target === "new" && (
                <div className="ob-new-campaign">
                  <label className="sg-field"><span>Campaign name</span><input value={newName} onChange={(event) => setNewName(event.target.value)} placeholder="e.g. Apollo: Texas SaaS founders" /></label>
                  <label className="sg-field"><span>Industry</span><input value={newIndustry} onChange={(event) => setNewIndustry(event.target.value)} placeholder="e.g. SaaS" /></label>
                  <label className="sg-field"><span>Location</span><input value={newLocation} onChange={(event) => setNewLocation(event.target.value)} placeholder="e.g. Texas" /></label>
                </div>
              )}
            </div>
            <div className="ob-map">
              {FIELD_ORDER.map((field) => {
                const header = mapping[field] || "";
                const index = header ? preview.headers.indexOf(header) : -1;
                const sample = index >= 0 ? preview.rows.map((row) => row[index]).find((value) => value) : "";
                return (
                  <label key={field} className={`ob-map-row ${header ? "set" : ""} ${KEY_FIELDS.has(field) ? "key" : ""}`}>
                    <span>{preview.fields[field] || field}</span>
                    <select value={header} onChange={(event) => setMapping((current) => ({ ...current, [field]: event.target.value }))}>
                      <option value="">Not in file</option>
                      {preview.headers.map((item) => <option key={item} value={item}>{item}</option>)}
                    </select>
                    <small title={sample || ""}>{sample || "-"}</small>
                  </label>
                );
              })}
            </div>
            {mappedColumns.length > 0 && (
              <div className="ob-preview">
                <table>
                  <thead><tr>{mappedColumns.map((item) => <th key={item.field}>{preview.fields[item.field]}</th>)}</tr></thead>
                  <tbody>
                    {preview.rows.slice(0, 4).map((row, rowIndex) => (
                      <tr key={rowIndex}>{mappedColumns.map((item) => <td key={item.field}>{row[item.index] || ""}</td>)}</tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <small className="sg-hint">Rows for the same company are grouped into one lead; each person (name, title, email) is saved as a decision-maker so you can target by title. Leads already in the campaign are merged, not duplicated.</small>
            <footer>
              <button type="button" className="button button-secondary" onClick={() => { setPreview(null); setError(""); }} disabled={busy}><ArrowLeft size={16} /> Back</button>
              <button type="button" className="button button-primary" disabled={!canImport || busy} onClick={() => void runImport()}>
                {busy ? <Loader2 size={16} className="spin" /> : <Upload size={16} />} {busy ? "Importing…" : `Import ${Math.min(preview.total_rows, 5000).toLocaleString()} rows`}
              </button>
            </footer>
          </div>
        )}

        {step === 3 && result && (
          <div className="ob-body ob-done">
            <div className="ob-done-icon"><Check size={28} /></div>
            <h4>Imported into “{result.campaign_name}”</h4>
            <div className="ob-done-stats">
              <span><b>{result.created}</b> new compan{result.created === 1 ? "y" : "ies"}</span>
              <span><b>{result.merged}</b> merged</span>
              <span><b>{result.people_added}</b> people</span>
              {result.skipped_rows > 0 && <span className="warn"><b>{result.skipped_rows}</b> skipped (no company/website/email)</span>}
            </div>
            <p className="sg-hint">Next: run AI Analyze or website checks on them, or write emails in the Outreach tab.</p>
            <footer>
              <button type="button" className="button button-secondary" onClick={() => { setResult(null); setPreview(null); setFile(null); setPasted(""); setSheetUrl(""); }}>Import more</button>
              <button type="button" className="button button-primary" onClick={() => onImported(result.campaign_id)}>Open campaign</button>
            </footer>
          </div>
        )}
      </div>
    </div>
  );
}
