import { useCallback, useEffect, useRef, useState } from 'react';
import { CheckCircle2, Download, Eye, FileWarning, RefreshCw, Shuffle, XCircle } from 'lucide-react';
import { CONVERTER_EXTENSIONS, cloudApi, pollJob, selectConvertibleFiles, uploadFiles } from '../../services/cloudApi';
import CloudFilePicker from './CloudFilePicker';
import QualityBadge from '../converter/QualityBadge';
import { isExactLayoutName } from '../converter/qualityHelpers';
import { DownloadLink, ErrorBanner, JobFooter, ProgressCard } from './cloudShared';
import { rememberedJob, rememberJob, uploadDetail, useCloudLimits } from './cloudHelpers';
import ConnectedSteps from '../motion/ConnectedSteps';
import { burst } from '../motion/particleBurst';

const CLOUD_STEPS = ['Upload', 'Choose format', 'Convert', 'Download'];

/** Where the web converter is in its workflow, for the connected step indicator. */
function cloudStep(stage, uploadProgress, job, outputCount) {
  if (stage === 'uploading') {
    return { current: 0, fraction: uploadProgress?.totalBytes ? uploadProgress.sentBytes / uploadProgress.totalBytes : 0 };
  }
  if (stage === 'choose') return { current: 1 };
  if (stage === 'working' || stage === 'stalled') return { current: 2, fraction: (job?.progress_pct || 0) / 100 };
  if (stage === 'done') return outputCount > 0 ? { current: CLOUD_STEPS.length } : { current: 2, failed: true };
  return { current: 0 };
}

const JOB_KEY = 'taskpilot.cloud.converterJob';

/** Files of the last selection that were not uploaded, each with the reason. */
function SkippedFiles({ files, onDismiss }) {
  if (!files?.length) return null;
  return (
    <div role="status" className="px-4 py-3 rounded-xl bg-amber-50 border border-amber-200 text-xs text-amber-900 space-y-1.5" data-testid="cloud-skipped-files">
      <div className="flex items-center gap-2 font-semibold">
        <FileWarning size={14} className="flex-shrink-0" />
        <span className="flex-1">
          {files.length === 1 ? '1 file was not added' : `${files.length} files were not added`} and won&apos;t be converted:
        </span>
        {onDismiss && (
          <button type="button" onClick={onDismiss} className="font-semibold underline cursor-pointer">
            Dismiss
          </button>
        )}
      </div>
      <ul className="space-y-0.5 pl-6 list-disc">
        {files.map((f, i) => (
          <li key={`${f.name}-${i}`}>
            <span className="font-medium">{f.name}</span>: {f.reason}
          </li>
        ))}
      </ul>
    </div>
  );
}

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
  const [stage, setStage] = useState('idle'); // idle | uploading | choose | working | stalled | done
  const [uploadProgress, setUploadProgress] = useState(null);
  const [target, setTarget] = useState(null);
  const [mode, setMode] = useState(null);
  const [previewFile, setPreviewFile] = useState(null);
  const [error, setError] = useState(null);
  const [skipped, setSkipped] = useState([]);
  const resultTitleRef = useRef(null);
  const burstJobRef = useRef(null);
  const mounted = useRef(true);
  const pollAbort = useRef(null);
  const extensions = limits?.converter_extensions?.length ? limits.converter_extensions : CONVERTER_EXTENSIONS;

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      pollAbort.current?.abort();
    };
  }, []);

  const reset = useCallback(() => {
    pollAbort.current?.abort();
    rememberJob(JOB_KEY, null);
    setJob(null);
    setInspection(null);
    setTarget(null);
    setMode(null);
    setPreviewFile(null);
    setStage('idle');
    setUploadProgress(null);
    setError(null);
    setSkipped([]);
  }, []);

  // Leaving a batch that was never converted releases it (its files are deleted at once,
  // so it stops counting toward the active-job limit). Finished jobs need no release: the
  // server no longer counts them, and their downloads stay in Processing History.
  const discardUnconverted = useCallback(() => {
    if (job?.job_id && job.status === 'UPLOADING') cloudApi.deleteJob(job.job_id).catch(() => {});
    reset();
  }, [job, reset]);

  const follow = useCallback(async (jobId) => {
    pollAbort.current?.abort();
    const controller = new AbortController();
    pollAbort.current = controller;
    setStage('working');
    setError(null);
    let finished;
    try {
      finished = await pollJob(jobId, { onUpdate: (j) => mounted.current && setJob(j), signal: controller.signal });
    } catch (err) {
      if (err?.name === 'AbortError' || !mounted.current) return;
      if (err?.status === 404 || err?.status === 410) {
        rememberJob(JOB_KEY, null);
        setError(err.message);
        setStage('idle');
        return;
      }
      setError(err.message || 'The conversion status could not be checked.');
      setStage('stalled'); // never an endless spinner: the user can check again
      return;
    }
    if (!mounted.current) return;
    setJob(finished);
    if (finished.status === 'FAILED') setError(finished.error_message || 'The conversion failed.');
    setStage(finished.status === 'PROCESSING' ? 'stalled' : 'done');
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
      // Files that cannot be converted are left out one by one, with the reason; the
      // rest of the selection goes ahead.
      const { accepted, rejected, batchError } = selectConvertibleFiles(files, limits, extensions);
      setSkipped(rejected);
      if (batchError) {
        setError(batchError);
        return;
      }
      if (accepted.length === 0) {
        setError(rejected.length === 1 ? "The selected file can't be converted." : "None of the selected files can be converted.");
        return;
      }
      setStage('uploading');
      let created = null;
      const refused = [];
      try {
        created = await cloudApi.createJob('converter');
        rememberJob(JOB_KEY, created.job_id);
        setJob(created);
        const uploaded = await uploadFiles(
          created.job_id,
          accepted.map((file) => ({ file, name: file.name })),
          { onProgress: (p) => mounted.current && setUploadProgress(p), continueOnReject: true, rejected: refused },
        );
        if (!mounted.current) return;
        if (refused.length) setSkipped((prev) => [...prev, ...refused]);
        if (uploaded.length === 0) {
          cloudApi.deleteJob(created.job_id).catch(() => {});
          rememberJob(JOB_KEY, null);
          setJob(null);
          setStage('idle');
          setUploadProgress(null);
          setError('None of the selected files could be uploaded.');
          return;
        }
        await loadInspection(created.job_id);
      } catch (err) {
        if (!mounted.current) return;
        if (created) cloudApi.deleteJob(created.job_id).catch(() => {});
        const keep = [...rejected, ...refused];
        reset();
        setSkipped(keep);
        setError(err.message);
      }
    },
    [extensions, limits, loadInspection, reset],
  );

  const selectedTarget = inspection?.compatible_targets?.find((t) => t.target_format === target) || null;

  const handleConvert = useCallback(async () => {
    if (!job || !target) return;
    setError(null);
    try {
      await cloudApi.convert(job.job_id, target, mode);
    } catch (err) {
      if (!mounted.current) return;
      // The request may have reached the server even though no answer came back: look
      // at the job before reporting a failure, so a started conversion is followed.
      if (err?.isNetworkError || err?.isTimeout || err?.status >= 500) {
        try {
          const current = await cloudApi.getJob(job.job_id, { timeoutMs: 30000 });
          if (current && current.status !== 'UPLOADING') {
            await follow(job.job_id);
            return;
          }
        } catch {
          // fall through to the original error
        }
      }
      if (mounted.current) setError(err.message);
      return;
    }
    await follow(job.job_id);
  }, [follow, job, mode, target]);

  const items = job?.result?.items || [];
  const outputsById = Object.fromEntries((job?.outputs || []).map((o) => [o.file_id, o]));
  const outputCount = job?.outputs?.length || 0;
  const doneJob = stage === 'done' && outputCount > 0 ? job?.job_id : null;

  // One particle burst when a conversion finishes with downloads ready (interaction 22).
  useEffect(() => {
    if (!doneJob || burstJobRef.current === doneJob) return;
    burstJobRef.current = doneJob;
    burst(resultTitleRef.current);
  }, [doneJob]);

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

      <div className="desk-card rounded-2xl px-5 py-3.5">
        <ConnectedSteps label="Conversion steps" steps={CLOUD_STEPS} {...cloudStep(stage, uploadProgress, job, outputCount)} />
      </div>

      <ErrorBanner message={error} onDismiss={() => setError(null)} />
      <SkippedFiles files={skipped} onDismiss={() => setSkipped([])} />

      {stage === 'idle' && <CloudFilePicker onFiles={handleFiles} accept={extensions.join(',')} limits={limits} />}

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
          <JobFooter job={job} onDeleted={reset} onNew={discardUnconverted} newLabel="Choose other files" />
        </>
      )}

      {stage === 'working' && <ProgressCard label={job?.phase_label || 'Converting...'} pct={job?.progress_pct ?? null} />}

      {stage === 'stalled' && job && (
        <div className="desk-card rounded-2xl p-5 space-y-3" data-testid="cloud-converter-stalled">
          <p className="text-sm font-semibold text-[#191A1D]">{job.phase_label || 'Converting...'}</p>
          <p className="text-xs text-[#85858D]">
            The conversion may still be running on the server. Check again in a moment; if it has finished, the results appear here.
          </p>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() => follow(job.job_id)}
              className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] text-white text-xs font-semibold cursor-pointer"
            >
              <RefreshCw size={14} /> Check again
            </button>
            <button
              type="button"
              onClick={reset}
              className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] border border-[#191A1D]/[0.1] text-xs font-semibold text-[#191A1D] cursor-pointer"
            >
              Start over
            </button>
          </div>
        </div>
      )}

      {stage === 'done' && job && (
        <>
          <div className="desk-card rounded-2xl p-5 space-y-3" data-testid="cloud-converter-result">
            <div className="flex flex-wrap items-center gap-3">
              <h3 ref={resultTitleRef} className="flex-1 text-sm font-bold text-[#191A1D] font-display">{job.phase_label}</h3>
              {job.files_available && outputCount > 1 && (
                <a
                  href={cloudApi.downloadAllUrl(job.job_id)}
                  download="TaskPilot-converted.zip"
                  rel="noopener"
                  className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-[#191A1D] hover:bg-black text-white text-xs font-semibold"
                >
                  <Download size={14} /> Download all ({outputCount} files, ZIP)
                </a>
              )}
            </div>
            {items.map((item, i) => {
              const ids = item.output_file_ids?.length ? item.output_file_ids : item.output_file_id ? [item.output_file_id] : [];
              const outs = ids.map((id) => outputsById[id]).filter(Boolean);
              return (
                <div key={`${item.name}-${i}`} className="space-y-2 text-xs">
                  <div className="flex flex-wrap items-center gap-3">
                    {item.status === 'COMPLETED' ? (
                      <CheckCircle2 size={14} className="text-emerald-600" />
                    ) : item.status === 'SKIPPED' ? (
                      <FileWarning size={14} className="text-amber-600" />
                    ) : (
                      <XCircle size={14} className="text-red-600" />
                    )}
                    <span className="flex-1 min-w-[160px] truncate text-[#191A1D]">{item.name}</span>
                    {item.status === 'COMPLETED' && <QualityBadge quality={item.quality} />}
                    {outs.length > 1 && <span className="text-[#85858D]">{outs.length} files</span>}
                    {outs.length === 0 && (
                      <span className={item.status === 'SKIPPED' ? 'text-amber-800' : 'text-red-700'}>
                        {item.status === 'SKIPPED' ? `Skipped: ${item.error_message || 'cannot be converted.'}` : item.error_message || 'Not converted'}
                      </span>
                    )}
                  </div>
                  {item.status === 'COMPLETED' && item.quality?.summary && (
                    <p className="pl-6 text-[11px] text-[#5A5B63]">{item.quality.summary}</p>
                  )}
                  {outs.length > 0 && (
                    <div className={`flex flex-wrap items-center gap-2 ${outs.length > 1 ? 'pl-6' : ''}`}>
                      {outs.map((out) => (
                        <span key={out.file_id} className="inline-flex items-center gap-2">
                          <button
                            type="button"
                            onClick={() => setPreviewFile(out)}
                            aria-label={`Preview ${out.name}`}
                            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl bg-[#F5F5F2] hover:bg-[#EAEAE4] border border-[#191A1D]/[0.1] font-semibold cursor-pointer"
                          >
                            <Eye size={13} /> Preview
                          </button>
                          <DownloadLink jobId={job.job_id} file={out} />
                          {isExactLayoutName(out.name) && (
                            <span className="text-[11px] text-[#5A5B63]">Exact layout copy: image-based, text not editable</span>
                          )}
                        </span>
                      ))}
                    </div>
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
