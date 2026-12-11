import { useCallback, useEffect, useRef, useState } from 'react';
import { CheckCircle2, Eye, FileWarning, RefreshCw, Shuffle, XCircle } from 'lucide-react';
import { checkSelection, cloudApi, pollJob, uploadFiles } from '../../services/cloudApi';
import CloudFilePicker from './CloudFilePicker';
import { DownloadLink, ErrorBanner, JobFooter, ProgressCard } from './cloudShared';
import { rememberedJob, rememberJob, uploadDetail, useCloudLimits } from './cloudHelpers';

const JOB_KEY = 'taskpilot.cloud.converterJob';
const ACCEPT = '.png,.jpg,.jpeg,.webp,.gif,.bmp,.pdf,.docx,.pptx,.xlsx,.csv,.txt,.md,.html,.htm,.json';

export function CloudPreview({ jobId, file, onClose }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let active = true;
    cloudApi
      .preview(jobId, file.file_id)
      .then((d) => active && setData(d))
      .catch((e) => active && setError(e.message));
    return () => {
      active = false;
    };
  }, [jobId, file.file_id]);

  let body = <p className="text-xs text-[#85858D]">Loading preview...</p>;
  if (error) body = <p className="text-xs text-red-700">{error}</p>;
  else if (data?.preview_type === 'image')
    body = <img src={cloudApi.contentUrl(jobId, file.file_id)} alt={file.name} className="max-h-[360px] mx-auto rounded-lg" />;
  else if (data?.preview_type === 'pdf')
    body = (
      <img src={cloudApi.pdfPageUrl(jobId, file.file_id, 0)} alt={`${file.name}, page 1`} className="max-h-[420px] mx-auto rounded-lg border" />
    );
  else if (data?.preview_type === 'text')
    body = <pre className="text-[11px] whitespace-pre-wrap max-h-[360px] overflow-auto bg-[#F5F5F2] rounded-lg p-3">{data.text_content}</pre>;
  else if (data?.preview_type === 'table')
    body = (
      <div className="max-h-[360px] overflow-auto">
        <table className="text-[11px] w-full">
          <thead>
            <tr>
              {data.table_headers.map((h, i) => (
                <th key={i} className="text-left px-2 py-1 bg-[#F5F5F2]">
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data.table_rows.map((row, r) => (
              <tr key={r}>
                {row.map((c, i) => (
                  <td key={i} className="px-2 py-1 border-t border-[#191A1D]/[0.06]">
                    {c}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  else if (data?.preview_type === 'docx')
    body = (
      <div className="text-xs space-y-2 max-h-[360px] overflow-auto">
        {data.docx_paragraphs.map((p, i) => (
          <p key={i}>{p}</p>
        ))}
      </div>
    );
  else if (data) body = <p className="text-xs text-[#85858D]">{data.message || 'No preview is available for this file.'}</p>;

  return (
    <div className="desk-card rounded-2xl p-5 space-y-3" data-testid="cloud-preview">
      <div className="flex items-center gap-2">
        <Eye size={15} className="text-[#7770E8]" />
        <span className="text-sm font-semibold text-[#191A1D] flex-1 truncate">{file.name}</span>
        <button type="button" onClick={onClose} className="text-xs font-semibold text-[#85858D] hover:text-[#191A1D] cursor-pointer">
          Close
        </button>
      </div>
      {body}
    </div>
  );
}

export default function CloudConverterView() {
  const limits = useCloudLimits();
  const [job, setJob] = useState(null);
  const [inspection, setInspection] = useState(null);
  const [stage, setStage] = useState('idle'); // idle | uploading | choose | working | done
  const [uploadProgress, setUploadProgress] = useState(null);
  const [target, setTarget] = useState(null);
  const [mode, setMode] = useState(null);
  const [previewFile, setPreviewFile] = useState(null);
  const [error, setError] = useState(null);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const reset = useCallback(() => {
    rememberJob(JOB_KEY, null);
    setJob(null);
    setInspection(null);
    setTarget(null);
    setMode(null);
    setPreviewFile(null);
    setStage('idle');
    setUploadProgress(null);
    setError(null);
  }, []);

  const follow = useCallback(async (jobId) => {
    setStage('working');
    const finished = await pollJob(jobId, { onUpdate: (j) => mounted.current && setJob(j) });
    if (!mounted.current) return;
    setJob(finished);
    if (finished.status === 'FAILED') setError(finished.error_message || 'The conversion failed.');
    setStage('done');
  }, []);

  const loadInspection = useCallback(async (jobId) => {
    const data = await cloudApi.inspect(jobId);
    if (!mounted.current) return;
    setInspection(data);
    setStage('choose');
  }, []);

  // Restore this tab's job when coming back from another section
  useEffect(() => {
    const saved = rememberedJob(JOB_KEY);
    if (!saved) return;
    cloudApi
      .getJob(saved)
      .then(async (j) => {
        if (!mounted.current) return;
        if (!j || j.kind !== 'converter' || !j.files_available) {
          rememberJob(JOB_KEY, null);
          return;
        }
        setJob(j);
        if (j.status === 'UPLOADING' && j.file_count > 0) await loadInspection(j.job_id);
        else if (j.status === 'PROCESSING') await follow(j.job_id);
        else if (j.status !== 'UPLOADING') setStage('done');
        else rememberJob(JOB_KEY, null);
      })
      .catch(() => rememberJob(JOB_KEY, null));
  }, [follow, loadInspection]);

  const handleFiles = useCallback(
    async (files) => {
      setError(null);
      const check = checkSelection(files, limits);
      if (!check.ok) {
        setError(check.message);
        return;
      }
      const names = new Set();
      for (const f of files) {
        if (names.has(f.name.toLowerCase())) {
          setError(`Two selected files are both named "${f.name}". Rename one and try again.`);
          return;
        }
        names.add(f.name.toLowerCase());
      }
      setStage('uploading');
      let created = null;
      try {
        created = await cloudApi.createJob('converter');
        rememberJob(JOB_KEY, created.job_id);
        setJob(created);
        await uploadFiles(
          created.job_id,
          files.map((file) => ({ file, name: file.name })),
          { onProgress: (p) => mounted.current && setUploadProgress(p) },
        );
        await loadInspection(created.job_id);
      } catch (err) {
        if (!mounted.current) return;
        if (created) cloudApi.deleteJob(created.job_id).catch(() => {});
        reset();
        setError(err.message);
      }
    },
    [limits, loadInspection, reset],
  );

  const selectedTarget = inspection?.compatible_targets?.find((t) => t.target_format === target) || null;

  const handleConvert = useCallback(async () => {
    if (!job || !target) return;
    setError(null);
    try {
      await cloudApi.convert(job.job_id, target, mode);
      await follow(job.job_id);
    } catch (err) {
      if (mounted.current) setError(err.message);
    }
  }, [follow, job, mode, target]);

  const items = job?.result?.items || [];
  const outputsById = Object.fromEntries((job?.outputs || []).map((o) => [o.file_id, o]));

  return (
    <div className="max-w-5xl mx-auto px-6 py-8 space-y-5 animate-fade-in">
      <div className="flex items-center gap-2.5">
        <div className="w-9 h-9 rounded-xl bg-[#7770E8]/12 border border-[#7770E8]/25 flex items-center justify-center text-[#7770E8]">
          <Shuffle size={18} />
        </div>
        <div>
          <h2 className="text-2xl font-bold text-[#191A1D] font-display tracking-tight">File Converter</h2>
          <p className="text-sm text-[#85858D]">Upload files, pick a format, and download the converted copies.</p>
        </div>
      </div>

      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      {stage === 'idle' && <CloudFilePicker onFiles={handleFiles} accept={ACCEPT} limits={limits} />}

      {stage === 'uploading' && (
        <ProgressCard
          label="Uploading files..."
          pct={uploadProgress?.totalBytes ? (100 * uploadProgress.sentBytes) / uploadProgress.totalBytes : 0}
          detail={uploadDetail(uploadProgress)}
        />
      )}

      {stage === 'choose' && inspection && (
        <>
          <div className="desk-card rounded-2xl p-4 space-y-1">
            {inspection.files.map((f) => (
              <div key={f.file_id || f.name} className="flex items-center gap-3 px-3 py-2 text-xs">
                {f.valid ? (
                  <CheckCircle2 size={14} className="text-emerald-600 flex-shrink-0" />
                ) : (
                  <FileWarning size={14} className="text-amber-600 flex-shrink-0" />
                )}
                <span className="flex-1 truncate text-[#191A1D]">{f.name}</span>
                <span className="text-[#85858D]">{f.valid ? `${f.source_format} · ${f.size_formatted}` : f.error_message}</span>
              </div>
            ))}
          </div>

          <div className="desk-card rounded-2xl p-5 space-y-4">
            <h3 className="text-sm font-bold text-[#191A1D] font-display">Convert to</h3>
            {inspection.compatible_targets.length === 0 ? (
              <p className="text-xs text-[#85858D]">These files have no common conversion format.</p>
            ) : (
              <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="Target format">
                {inspection.compatible_targets.map((t) => (
                  <button
                    key={t.target_format}
                    type="button"
                    role="radio"
                    aria-checked={target === t.target_format}
                    disabled={t.supported === false}
                    title={t.limitation_note || t.requires_optional || t.label}
                    onClick={() => {
                      setTarget(t.target_format);
                      const def = (t.mode_options || []).find((m) => m.default) || (t.mode_options || [])[0];
                      setMode(def ? def.id : null);
                    }}
                    className={`px-3.5 py-2 rounded-xl text-xs font-semibold border cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed ${
                      target === t.target_format
                        ? 'bg-[#7770E8] text-white border-[#7770E8]'
                        : 'bg-white text-[#191A1D] border-[#191A1D]/[0.12] hover:border-[#7770E8]/50'
                    }`}
                  >
                    {t.short_label || t.target_format}
                  </button>
                ))}
              </div>
            )}
            {selectedTarget?.mode_options?.length > 0 && (
              <div className="flex flex-wrap gap-3">
                {selectedTarget.mode_options.map((m) => (
                  <label key={m.id} className="flex items-center gap-2 text-xs text-[#191A1D] cursor-pointer" title={m.description}>
                    <input type="radio" name="cloud-conv-mode" checked={mode === m.id} onChange={() => setMode(m.id)} className="accent-[#7770E8]" />
                    {m.label}
                  </label>
                ))}
              </div>
            )}
            {selectedTarget?.limitation_note && <p className="text-xs text-amber-800">{selectedTarget.limitation_note}</p>}
            <button
              type="button"
              onClick={handleConvert}
              disabled={!target}
              className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] disabled:opacity-50 text-white text-xs font-semibold shadow-[0_8px_20px_-6px_rgba(119,112,232,0.5)] cursor-pointer disabled:cursor-not-allowed"
            >
              <RefreshCw size={14} />
              Convert {inspection.valid_count} file{inspection.valid_count === 1 ? '' : 's'}
            </button>
          </div>
          <JobFooter job={job} onDeleted={reset} onNew={reset} newLabel="Choose other files" />
        </>
      )}

      {stage === 'working' && <ProgressCard label={job?.phase_label || 'Converting...'} pct={job?.progress_pct ?? null} />}

      {stage === 'done' && job && (
        <>
          <div className="desk-card rounded-2xl p-5 space-y-3" data-testid="cloud-converter-result">
            <h3 className="text-sm font-bold text-[#191A1D] font-display">{job.phase_label}</h3>
            {items.map((item, i) => {
              const out = item.output_file_id ? outputsById[item.output_file_id] : null;
              return (
                <div key={`${item.name}-${i}`} className="flex flex-wrap items-center gap-3 text-xs">
                  {item.status === 'COMPLETED' ? (
                    <CheckCircle2 size={14} className="text-emerald-600" />
                  ) : (
                    <XCircle size={14} className="text-red-600" />
                  )}
                  <span className="flex-1 min-w-[160px] truncate text-[#191A1D]">{item.name}</span>
                  {out ? (
                    <>
                      <button
                        type="button"
                        onClick={() => setPreviewFile(out)}
                        className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] border border-[#191A1D]/[0.1] font-semibold cursor-pointer"
                      >
                        <Eye size={13} /> Preview
                      </button>
                      <DownloadLink jobId={job.job_id} file={out} />
                    </>
                  ) : (
                    <span className="text-red-700">{item.error_message || 'Not converted'}</span>
                  )}
                </div>
              );
            })}
            {!job.files_available && <p className="text-xs text-[#85858D]">The files of this job were deleted.</p>}
          </div>
          {previewFile && job.files_available && (
            <CloudPreview
              key={previewFile.file_id}
              jobId={job.job_id}
              file={previewFile}
              onClose={() => setPreviewFile(null)}
            />
          )}
          <JobFooter job={job} onDeleted={reset} onNew={reset} newLabel="Convert more files" />
        </>
      )}
    </div>
  );
}
