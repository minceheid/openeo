import { useEffect, useRef, useState } from "react";
import { buildUrl } from "./utils/funcs";
import { useToastContext } from "./openeo-Toast";

// Asks the owner to agree to version reports (lib/versionreport.py). Consent must be a free
// choice, so both buttons look the same and there is no other way to close it.
export default function VersionReportPrompt({ status }) {
  const addToast = useToastContext();
  const dialog = useRef(null);
  const [saving, setSaving] = useState(false);
  const [answered, setAnswered] = useState(false);

  useEffect(() => dialog.current?.focus(), []);

  const answer = async (agreed) => {
    setSaving(true);
    try {
      const settings = { "versionreport:agreed": agreed };
      if (!agreed) settings["versionreport:declined_version"] = status.app_version;
      const res = await fetch(buildUrl("setsettings"), {
        method: "POST",
        body: new URLSearchParams(settings),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      setAnswered(true);
      if (agreed) addToast({ type: "success", title: "Thank you", message: "Your charger will be counted" });
    } catch (err) {
      addToast({ type: "error", title: "Failure", message: "Your answer was not saved: " + err.message });
      setSaving(false);
    }
  };

  if (answered) return null;

  const button =
    "flex-1 px-4 py-3 rounded-2xl bg-white/15 hover:bg-white/25 text-white font-semibold transition disabled:opacity-40";

  return (
    <div className="fixed inset-0 z-[2000] flex items-center justify-center bg-black/60 backdrop-blur-sm">
      <div
        ref={dialog}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-labelledby="versionReportTitle"
        className="w-[90%] max-w-lg bg-gray-900 text-white rounded-2xl shadow-2xl p-6 outline-none"
      >
        <h2 id="versionReportTitle" className="text-2xl font-semibold mb-4">
          Can we count your charger?
        </h2>
        <div className="text-white/80 leading-relaxed space-y-3">
          <p>
            We would like to know how many chargers OpenEO has saved from landfill, and which versions
            people are running.
          </p>
          <p>
            If you agree, your charger will send its charger ID
            {status.eo_serial_number && ` (${status.eo_serial_number})`} and OpenEO version (
            {status.app_version}) to openeo.uk once a day. Nothing else is sent.
          </p>
          <p>
            You can change your mind at any time in Settings, under Version Reporting. See our{" "}
            <a className="underline" href="https://openeo.uk/privacy.html" target="_blank" rel="noreferrer">
              privacy policy
            </a>
            .
          </p>
        </div>
        <div className="mt-6 flex gap-3">
          <button className={button} disabled={saving} onClick={() => answer(true)}>
            Yes, count it
          </button>
          <button className={button} disabled={saving} onClick={() => answer(false)}>
            No thanks
          </button>
        </div>
      </div>
    </div>
  );
}
