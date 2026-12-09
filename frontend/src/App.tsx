import { Fragment, useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { createPortal } from 'react-dom';
import { AudioLines, Check, Clock3, Download, FileAudio2, Headphones, Link2, LoaderCircle, Music2, Pause, Play, Plus, RotateCcw, Smartphone, Upload, Volume2, X } from 'lucide-react';

type Job = {
  id: string;
  filename: string;
  size_bytes: number;
  duration_seconds: number;
  status: 'queued' | 'processing' | 'failed' | 'completed';
  source_type?: 'upload' | 'youtube';
  progress?: number;
  progress_stage?: string | null;
  queue_position?: number | null;
  estimated_start_seconds?: number | null;
  error?: string | null;
  access_token: string;
  saved_at: number;
  expires_at?: string;
};

type SectionRange = { start: number; end: number };
type ProjectSettings = {
  tracks: Record<string, { enabled: boolean; gain: number; muted: boolean }>;
  solo: string | null;
  start_cue_enabled: boolean;
  start_cue_offset: number;
  format: string;
};
type TransferProgress = { stage: 'upload' | 'download' | 'processing'; loaded: number; total?: number; speed: number; label?: string };

const MAX_FILE_BYTES = 400 * 1024 * 1024;
const JOB_HISTORY_KEY = 'stemroom.jobs.v1';
const JOB_HISTORY_TTL_MS = 24 * 60 * 60 * 1000;
const STEMS = ['vocals', 'drums', 'bass', 'guitar', 'piano', 'other'] as const;

type InstallPromptEvent = Event & {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed'; platform: string }>;
};

function formatBytes(bytes: number) {
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatDuration(seconds: number) {
  const minutes = Math.floor(seconds / 60);
  const remainder = Math.floor(seconds % 60).toString().padStart(2, '0');
  return `${minutes}:${remainder}`;
}

function formatAudioTime(seconds: number) {
  return `${Math.max(0, seconds).toFixed(1)}s`;
}

function formatEta(seconds: number | null | undefined) {
  if (seconds == null || seconds <= 0) return 'starting shortly';
  if (seconds < 60) return 'under a minute';
  const minutes = Math.ceil(seconds / 60);
  if (minutes < 60) return `about ${minutes} min`;
  return `about ${Math.floor(minutes / 60)} hr ${minutes % 60} min`;
}

function formatRemaining(expiresAt: string | undefined, now: number) {
  if (!expiresAt) return '24:00:00';
  const remaining = Math.max(0, Math.floor((Date.parse(expiresAt) - now) / 1000));
  const days = Math.floor(remaining / 86400);
  const hours = Math.floor((remaining % 86400) / 3600);
  const minutes = Math.floor((remaining % 3600) / 60);
  const seconds = remaining % 60;
  const time = [hours, minutes, seconds].map((value) => String(value).padStart(2, '0')).join(':');
  return days > 0 ? `${days}d ${time}` : time;
}

function transferSpeed(bytesPerSecond: number) {
  if (bytesPerSecond >= 1024 * 1024) return `${(bytesPerSecond / (1024 * 1024)).toFixed(1)} MB/s`;
  if (bytesPerSecond >= 1024) return `${(bytesPerSecond / 1024).toFixed(0)} KB/s`;
  return `${Math.round(bytesPerSecond)} B/s`;
}

function transferUpdate(stage: 'upload' | 'download', loaded: number, total: number | undefined, startedAt: number): TransferProgress {
  const seconds = Math.max(0.001, (performance.now() - startedAt) / 1000);
  return { stage, loaded, total, speed: loaded / seconds };
}

function TransferIndicator({ progress }: { progress: TransferProgress }) {
  const percent = progress.total && progress.total > 0 ? Math.min(100, Math.round((progress.loaded / progress.total) * 100)) : null;
  const label = progress.label ?? (progress.stage === 'upload' ? 'Uploading project' : progress.stage === 'download' ? 'Downloading file' : 'Checking and importing project');
  return <div className={`transfer-progress${percent === null || progress.stage === 'processing' ? ' is-indeterminate' : ''}`} role="status" aria-live="polite">
    <div className="transfer-progress-label"><span>{label}</span><span>{progress.stage === 'processing' ? 'Please wait…' : `${percent === null ? formatBytes(progress.loaded) : `${percent}%`} · ${transferSpeed(progress.speed)}`}</span></div>
    <div className="transfer-progress-track" role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100} {...(percent === null || progress.stage === 'processing' ? {} : { 'aria-valuenow': percent })}>
      <span style={percent === null || progress.stage === 'processing' ? undefined : { width: `${percent}%` }} />
    </div>
  </div>;
}

function uploadProjectFile(file: File, onProgress: (progress: TransferProgress) => void): Promise<Record<string, unknown>> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const startedAt = performance.now();
    const form = new FormData();
    form.append('file', file);
    xhr.open('POST', '/api/jobs/import');
    xhr.responseType = 'json';
    xhr.upload.onprogress = (event) => onProgress(transferUpdate('upload', event.loaded, event.lengthComputable ? event.total : undefined, startedAt));
    xhr.upload.onload = () => onProgress({ stage: 'processing', loaded: file.size, total: file.size, speed: 0 });
    xhr.onload = () => {
      const result = xhr.response as Record<string, unknown> | null;
      if (xhr.status >= 200 && xhr.status < 300 && result) resolve(result);
      else reject(new Error(typeof result?.detail === 'string' ? result.detail : `Project import failed (${xhr.status || 'network error'}).`));
    };
    xhr.onerror = () => reject(new Error('Project upload could not be completed.'));
    xhr.onabort = () => reject(new Error('Project upload was cancelled.'));
    xhr.send(form);
  });
}

function postBlobWithProgress(
  url: string,
  token: string,
  body: unknown,
  downloadLabel: string,
  onProgress: (progress: TransferProgress) => void,
): Promise<{ blob: Blob; filename: string | null }> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    let lastProgressAt: number | null = null;
    let lastLoaded = 0;
    xhr.open('POST', url);
    xhr.setRequestHeader('Content-Type', 'application/json');
    xhr.setRequestHeader('X-Job-Token', token);
    xhr.responseType = 'blob';
    xhr.onprogress = (event) => {
      const now = performance.now();
      const elapsed = lastProgressAt === null ? 0 : (now - lastProgressAt) / 1000;
      const speed = elapsed > 0 ? (event.loaded - lastLoaded) / elapsed : 0;
      lastProgressAt = now;
      lastLoaded = event.loaded;
      onProgress({ stage: 'download', loaded: event.loaded, total: event.lengthComputable ? event.total : undefined, speed, label: downloadLabel });
    };
    xhr.onload = async () => {
      const blob = xhr.response as Blob;
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve({ blob, filename: xhr.getResponseHeader('X-Export-Filename') });
        return;
      }
      let message = `Export failed (${xhr.status || 'network error'}).`;
      try {
        const result = JSON.parse(await blob.text()) as { detail?: string };
        if (result.detail) message = result.detail;
      } catch { /* Keep the status-based error for non-JSON responses. */ }
      reject(new Error(message));
    };
    xhr.onerror = () => reject(new Error('File download could not be completed.'));
    xhr.onabort = () => reject(new Error('File download was cancelled.'));
    xhr.send(JSON.stringify(body));
  });
}

function defaultProjectSettings(): ProjectSettings {
  return {
    tracks: Object.fromEntries(STEMS.map((stem) => [stem, { enabled: true, gain: 100, muted: false }])),
    solo: null,
    start_cue_enabled: false,
    start_cue_offset: 0,
    format: 'mp3',
  };
}

function readProjectSettings(key: string): ProjectSettings {
  const defaults = defaultProjectSettings();
  try {
    const saved = JSON.parse(localStorage.getItem(key) ?? 'null') as Partial<ProjectSettings> | null;
    if (!saved || typeof saved !== 'object') return defaults;
    for (const stem of STEMS) {
      const track = saved.tracks?.[stem];
      if (!track) continue;
      defaults.tracks[stem] = {
        enabled: typeof track.enabled === 'boolean' ? track.enabled : true,
        gain: typeof track.gain === 'number' ? Math.max(0, Math.min(150, track.gain)) : 100,
        muted: typeof track.muted === 'boolean' ? track.muted : false,
      };
    }
    defaults.solo = typeof saved.solo === 'string' && STEMS.includes(saved.solo as typeof STEMS[number]) ? saved.solo : null;
    defaults.start_cue_enabled = Boolean(saved.start_cue_enabled);
    defaults.start_cue_offset = typeof saved.start_cue_offset === 'number' ? Math.max(-30, Math.min(600, saved.start_cue_offset)) : 0;
    defaults.format = ['mp3', 'wav', 'flac'].includes(saved.format ?? '') ? saved.format! : 'mp3';
    return defaults;
  } catch { return defaults; }
}

function readJobHistory(): Job[] {
  try {
    const saved = JSON.parse(localStorage.getItem(JOB_HISTORY_KEY) ?? '[]') as Job[];
    const cutoff = Date.now() - JOB_HISTORY_TTL_MS;
    return Array.isArray(saved)
      ? saved.filter((job) => job && typeof job.id === 'string' && typeof job.access_token === 'string' && typeof job.saved_at === 'number' && ['queued', 'processing', 'completed', 'failed'].includes(job.status) && (job.expires_at ? Date.parse(job.expires_at) > Date.now() : job.saved_at > cutoff))
      : [];
  } catch {
    return [];
  }
}

export default function App() {
  const inputRef = useRef<HTMLInputElement>(null);
  const projectInputRef = useRef<HTMLInputElement>(null);
  const [jobs, setJobs] = useState<Job[]>(readJobHistory);
  const jobsRef = useRef<Job[]>(jobs);
  const [isDragging, setIsDragging] = useState(false);
  const [isUploading, setIsUploading] = useState(false);
  const [importProgress, setImportProgress] = useState<TransferProgress | null>(null);
  const [sourceMode, setSourceMode] = useState<'file' | 'youtube'>('youtube');
  const [youtubeUrl, setYoutubeUrl] = useState('');
  const [error, setError] = useState('');
  const [installPrompt, setInstallPrompt] = useState<InstallPromptEvent | null>(null);
  const [portalStats, setPortalStats] = useState<{ conversions: number; exports: number } | null>(null);
  const [activeStatTip, setActiveStatTip] = useState<'conversions' | 'exports' | null>(null);
  const [clockNow, setClockNow] = useState(Date.now());
  const [resettingJob, setResettingJob] = useState<string | null>(null);
  const [expiryError, setExpiryError] = useState<Record<string, string>>({});

  useEffect(() => {
    const timer = window.setInterval(() => setClockNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  async function refreshPortalStats() {
    try {
      const response = await fetch('/api/stats');
      if (!response.ok) return;
      const result = await response.json();
      if (Number.isInteger(result.conversions) && result.conversions >= 0 && Number.isInteger(result.exports) && result.exports >= 0) {
        setPortalStats({ conversions: result.conversions, exports: result.exports });
      }
    } catch {
      // Keep the counter placeholder if the stats endpoint is temporarily unavailable.
    }
  }

  function saveJobs(nextJobs: Job[]) {
    jobsRef.current = nextJobs;
    setJobs(nextJobs);
    try {
      localStorage.setItem(JOB_HISTORY_KEY, JSON.stringify(nextJobs));
    } catch {
      setError('This browser could not save your 24-hour job history. Check available site storage.');
    }
  }

  function addJob(job: Omit<Job, 'saved_at'>) {
    const savedJob = { ...job, saved_at: Date.now() };
    saveJobs([savedJob, ...jobsRef.current.filter((existing) => existing.id !== savedJob.id)]);
  }

  function updateJob(jobId: string, update: Partial<Job>) {
    saveJobs(jobsRef.current.map((existing) => existing.id === jobId ? { ...existing, ...update } : existing));
  }

  function removeJob(jobId: string) {
    saveJobs(jobsRef.current.filter((existing) => existing.id !== jobId));
  }

  async function resetExpiry(job: Job) {
    setResettingJob(job.id);
    setExpiryError((current) => ({ ...current, [job.id]: '' }));
    try {
      const response = await fetch(`/api/jobs/${job.id}/reset-expiry`, {
        method: 'POST',
        headers: { 'X-Job-Token': job.access_token },
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? 'Could not reset workflow time.');
      updateJob(job.id, { expires_at: result.expires_at, saved_at: Date.now() });
    } catch (reason) {
      setExpiryError((current) => ({ ...current, [job.id]: reason instanceof Error ? reason.message : 'Could not reset workflow time.' }));
    } finally {
      setResettingJob(null);
    }
  }

  useEffect(() => {
    if (import.meta.env.PROD && 'serviceWorker' in navigator) {
      void navigator.serviceWorker.register('/sw.js').catch(() => undefined);
    }
    const beforeInstall = (event: Event) => {
      event.preventDefault();
      setInstallPrompt(event as InstallPromptEvent);
    };
    const installed = () => setInstallPrompt(null);
    window.addEventListener('beforeinstallprompt', beforeInstall);
    window.addEventListener('appinstalled', installed);
    return () => {
      window.removeEventListener('beforeinstallprompt', beforeInstall);
      window.removeEventListener('appinstalled', installed);
    };
  }, []);

  useEffect(() => { void refreshPortalStats(); }, []);

  async function installApp() {
    if (!installPrompt) return;
    await installPrompt.prompt();
    const choice = await installPrompt.userChoice;
    if (choice.outcome === 'accepted') setInstallPrompt(null);
  }

  const trackedJobs = jobs.filter((job) => ['queued', 'processing'].includes(job.status));
  const trackingKey = trackedJobs.map((job) => `${job.id}:${job.status}`).join('|');

  useEffect(() => {
    const controller = new AbortController();
    async function followEvents(activeJob: Job) {
      while (!controller.signal.aborted) {
        try {
          const response = await fetch(`/api/jobs/${activeJob.id}/events`, {
            headers: { 'X-Job-Token': activeJob.access_token },
            signal: controller.signal,
          });
          if (response.status === 404) {
            updateJob(activeJob.id, { status: 'failed', error: 'This job is no longer available. Jobs are kept for 24 hours.' });
            return;
          }
          if (!response.ok || !response.body) throw new Error('Job updates are temporarily unavailable.');
          const reader = response.body.getReader();
          const decoder = new TextDecoder();
          let buffer = '';
          while (!controller.signal.aborted) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            const frames = buffer.split(/\r?\n\r?\n/);
            buffer = frames.pop() ?? '';
            for (const frame of frames) {
              const data = frame.split(/\r?\n/).find((line) => line.startsWith('data: '));
              if (!data) continue;
              const status = JSON.parse(data.slice(6));
              updateJob(activeJob.id, status);
              if (status.status === 'completed') void refreshPortalStats();
              if (['failed', 'completed', 'cancelled'].includes(status.status)) return;
            }
          }
        } catch {
          if (controller.signal.aborted) return;
        }
        await new Promise((resolve) => window.setTimeout(resolve, 700));
      }
    }
    trackedJobs.forEach((job) => void followEvents(job));
    return () => controller.abort();
  }, [trackingKey]);

  useEffect(() => {
    const timeout = window.setInterval(() => {
      const cutoff = Date.now() - JOB_HISTORY_TTL_MS;
      const retained = jobsRef.current.filter((job) => Date.parse(job.expires_at ?? '') > Date.now() || (!job.expires_at && job.saved_at > cutoff));
      if (retained.length !== jobsRef.current.length) saveJobs(retained);
    }, 60_000);
    return () => window.clearInterval(timeout);
  }, []);

  async function submitFile(file?: File) {
    if (!file) return;
    setError('');
    if (file.size > MAX_FILE_BYTES) {
      setError('This file exceeds the current 400 MB upload limit.');
      return;
    }
    setIsUploading(true);
    const body = new FormData();
    body.append('file', file);
    try {
      const response = await fetch('/api/jobs', { method: 'POST', body });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? 'Upload could not be completed.');
      addJob(result as Omit<Job, 'saved_at'>);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Upload could not be completed.');
    } finally {
      setIsUploading(false);
      if (inputRef.current) inputRef.current.value = '';
    }
  }

  async function submitYoutubeUrl(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const url = youtubeUrl.trim();
    if (!url) return;
    setError('');
    setIsUploading(true);
    try {
      const response = await fetch('/api/jobs/youtube', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? 'YouTube URL could not be queued.');
      addJob(result as Omit<Job, 'saved_at'>);
      setYoutubeUrl('');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'YouTube URL could not be queued.');
    } finally {
      setIsUploading(false);
    }
  }

  async function importProject(file?: File) {
    if (!file) return;
    setError('');
    setIsUploading(true);
    setImportProgress({ stage: 'upload', loaded: 0, total: file.size, speed: 0 });
    try {
      const result = await uploadProjectFile(file, setImportProgress);
      const projectSettings = result.project_settings as { fine_tuning: boolean; sections: SectionRange[]; mixer_settings: ProjectSettings };
      try {
        localStorage.setItem(`audio-portal:sections:${result.id}`, JSON.stringify({ ranges: projectSettings.sections, fineTuning: projectSettings.fine_tuning }));
        localStorage.setItem(`audio-portal:mixer:${result.id}`, JSON.stringify(projectSettings.mixer_settings));
      } catch {
        setError('The project imported, but this browser could not save its section and mixer settings.');
      }
      delete result.project_settings;
      addJob(result as Omit<Job, 'saved_at'>);
      void refreshPortalStats();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Project could not be imported.');
    } finally {
      setIsUploading(false);
      setImportProgress(null);
      if (projectInputRef.current) projectInputRef.current.value = '';
    }
  }

  return (
    <main className="workspace">
      <header className="topbar">
        <a className="brand" href="#home" aria-label="Greeshmam Lab home">
          <span className="brand-mark"><AudioLines size={18} strokeWidth={2.2} /></span>
          <span>Greeshmam Lab</span>
        </a>
        <div className="topbar-right">
          {installPrompt && <button className="install-button" type="button" onClick={() => void installApp()}><Smartphone size={14} /> Install app</button>}
          <span className="service-dot" />LOCAL WORKSPACE
        </div>
      </header>

      <section className="intro" id="home">
        <div className="eyebrow"><span className="eyebrow-line" /> AUDIO WORKSPACE <span className="eyebrow-index">01 / INTAKE</span></div>
        <h1>Your audio<br /><span>tool.</span></h1>
        <p className="intro-copy">Separate a mix into the details as per your need.</p>
      </section>

      <section className="intake-section" aria-labelledby="intake-title">
        <div className="section-heading">
          <div><p className="section-index">01 — SOURCE</p><h2 id="intake-title">Bring in a track</h2></div>
          <div className="source-tools">
            <div className="source-tabs" role="group" aria-label="Source type">
              <button type="button" aria-pressed={sourceMode === 'youtube'} disabled={isUploading} onClick={() => setSourceMode('youtube')}><Link2 size={13} /> YouTube</button>
              <button type="button" aria-pressed={sourceMode === 'file'} disabled={isUploading} onClick={() => setSourceMode('file')}><Upload size={13} /> File</button>
            </div>
            {sourceMode === 'file' && <span className="formats">MP3 · WAV · FLAC · M4A · OGG · OPUS</span>}
          </div>
        </div>
        {sourceMode === 'file' ? (
          <div
            className={`drop-zone${isDragging ? ' is-dragging' : ''}${isUploading ? ' is-uploading' : ''}`}
            onDragOver={(event) => { event.preventDefault(); setIsDragging(true); }}
            onDragLeave={() => setIsDragging(false)}
            onDrop={(event) => { event.preventDefault(); setIsDragging(false); void submitFile(event.dataTransfer.files[0]); }}
          >
            <input ref={inputRef} className="visually-hidden" type="file" accept="audio/*,.flac,.mp3,.wav,.m4a,.ogg,.opus" onChange={(event) => void submitFile(event.target.files?.[0])} />
            <div className="drop-icon">{isUploading ? <LoaderCircle className="spin" size={22} /> : <Upload size={21} />}</div>
            <div className="drop-message">
              <h3>{isUploading ? 'Sending your audio…' : 'Drop an audio file here'}</h3>
              <p>{isUploading ? 'Checking file and preparing a private job.' : 'Up to 400 MB · no longer than 10 minutes'}</p>
            </div>
            <button className="browse-button" type="button" disabled={isUploading} onClick={() => inputRef.current?.click()}>
              <Plus size={16} /> Choose file
            </button>
            <div className="drop-corner" aria-hidden="true" />
          </div>
        ) : (
          <form className={`youtube-entry${isUploading ? ' is-uploading' : ''}`} onSubmit={(event) => void submitYoutubeUrl(event)}>
            <div className="drop-icon"><Link2 size={20} /></div>
            <label className="youtube-url-field">
              <span>YouTube video URL</span>
              <input type="url" inputMode="url" autoComplete="url" placeholder="https://www.youtube.com/watch?v=…" value={youtubeUrl} onChange={(event) => setYoutubeUrl(event.target.value)} required disabled={isUploading} />
            </label>
            <button className="browse-button" type="submit" disabled={isUploading || !youtubeUrl.trim()}>
              {isUploading ? <LoaderCircle className="spin" size={15} /> : <AudioLines size={15} />}
              {isUploading ? 'Queueing…' : 'Separate'}
            </button>
            <p className="youtube-note">Videos up to 10 minutes · only submit audio you are authorized to process.</p>
          </form>
        )}
        {error && <div className="feedback error" role="alert"><X size={16} />{error}</div>}
      </section>

      <section className="session-section" aria-labelledby="session-title">
        <div className="section-heading session-heading">
          <div><p className="section-index">02 — HISTORY</p><h2 id="session-title">Your workflows</h2></div>
          <div className="session-tools"><input ref={projectInputRef} className="visually-hidden" type="file" accept=".zip,application/zip" onChange={(event) => void importProject(event.target.files?.[0])} /><button className="project-import-button" type="button" disabled={isUploading} onClick={() => projectInputRef.current?.click()}><Upload size={14} /> Import project</button><span className="session-count">{String(jobs.length).padStart(2, '0')} <span>· 24H</span></span></div>
        </div>
        {importProgress && <TransferIndicator progress={importProgress} />}
        {jobs.length === 0 && !isUploading && (
          <div className="empty-session">
            <div className="empty-glyph"><Music2 size={20} /></div>
            <div><h3>No workflows yet</h3><p>Your submitted tracks will appear here and stay for 24 hours.</p></div>
            <span className="empty-rule" />
            <span className="empty-state">WAITING</span>
          </div>
        )}
        {isUploading && (
          <div className="empty-session loading-session"><div className="empty-glyph"><LoaderCircle className="spin" size={20} /></div><div><h3>Submitting your workflow</h3><p>It will be added to your history as soon as it is accepted.</p></div><span className="empty-rule" /><span className="empty-state">SUBMIT</span></div>
        )}
        {jobs.map((job) => (
          <div className="workflow-item" key={job.id}>
            <article className="job-row">
              <div className="track-icon"><FileAudio2 size={19} /></div>
              <div className="job-main"><h3>{job.filename}</h3><p>{job.source_type === 'youtube' ? (job.duration_seconds ? formatDuration(job.duration_seconds) : 'YouTube source') : `${formatDuration(job.duration_seconds)} · ${formatBytes(job.size_bytes)}`}</p><div className="workflow-expiry"><Clock3 size={12} /> {formatRemaining(job.expires_at, clockNow)} remaining <button type="button" onClick={() => void resetExpiry(job)} disabled={resettingJob === job.id || Date.parse(job.expires_at ?? '') <= clockNow}><RotateCcw size={12} />{resettingJob === job.id ? 'Resetting…' : 'Reset time'}</button></div>{expiryError[job.id] && <p className="expiry-error" role="alert">{expiryError[job.id]}</p>}</div>
              <div className={`job-status ${job.status}`}>
                {job.status === 'failed' ? <X size={14} /> : job.status === 'completed' ? <Check size={14} /> : job.status === 'processing' ? <LoaderCircle className="spin" size={14} /> : <Clock3 size={14} />}
                {job.status.toUpperCase()}
              </div>
              <button className="remove-button" type="button" aria-label={`Remove ${job.filename} from this browser's history`} title="Remove from this browser's history" onClick={() => removeJob(job.id)}><X size={16} /></button>
              {job.error && <p className="job-error">{job.error}</p>}
              {job.status === 'queued' && job.queue_position != null && (
                <div className="queue-estimate" role="status">
                  <Clock3 size={14} /> In queue · position {job.queue_position} · estimated start {formatEta(job.estimated_start_seconds)}
                  <span>Estimate may change as jobs finish.</span>
                </div>
              )}
              {job.status === 'processing' && (() => {
                const progress = Math.max(0, Math.min(1, job.progress ?? 0));
                const percentage = Math.round(progress * 100);
                return (
                  <div className="process-progress" role="status">
                    <div className="progress-label"><span>{job.progress_stage || 'Separating audio'}</span><strong>{percentage}%</strong></div>
                    <div className="progress-track" role="progressbar" aria-label="Audio separation progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percentage}>
                      <span style={{ width: `${percentage}%` }} />
                    </div>
                    <p>Your audio is processing. You can leave this page open; no need to submit it again.</p>
                  </div>
                );
              })()}
            </article>
            {job.status === 'completed' && <TrackMixer key={job.id} job={job} onExport={refreshPortalStats} />}
          </div>
        ))}
        <p className="history-retention">Your history is saved in this browser for 24 hours. You can close the app and return later.</p>
      </section>

      <footer className="footer">
        <span><Headphones size={14} /> TOKEN-GATED JOBS</span>
        <span>FILES AUTO-REMOVE AFTER 24 HOURS</span>
        <button className="footer-stat" type="button" aria-label={`Conversions - ${portalStats?.conversions.toLocaleString() ?? 'loading'}`} aria-expanded={activeStatTip === 'conversions'} onClick={() => setActiveStatTip(activeStatTip === 'conversions' ? null : 'conversions')}>
          C - {portalStats === null ? '—' : portalStats.conversions.toLocaleString()}
          <span className="footer-stat-tooltip" role="tooltip">Conversions - {portalStats === null ? '—' : portalStats.conversions.toLocaleString()}</span>
        </button>
        <button className="footer-stat" type="button" aria-label={`Exports - ${portalStats?.exports.toLocaleString() ?? 'loading'}`} aria-expanded={activeStatTip === 'exports'} onClick={() => setActiveStatTip(activeStatTip === 'exports' ? null : 'exports')}>
          E - {portalStats === null ? '—' : portalStats.exports.toLocaleString()}
          <span className="footer-stat-tooltip" role="tooltip">Exports - {portalStats === null ? '—' : portalStats.exports.toLocaleString()}</span>
        </button>
        <span className="footer-version">By Roy Varghese</span>
      </footer>
    </main>
  );
}

function SectionTimeInput({ label, value, min = 0, max, disabled, onChange }: { label: string; value: number; min?: number; max: number; disabled: boolean; onChange: (value: number) => void }) {
  const adjust = (delta: number) => onChange(Math.min(max, Math.max(0, Math.round((value + delta) * 10) / 10)));
  return <label className="section-time-control"><span className="section-time-label">{label} <small>(SEC)</small></span><span className="section-time-input">
    <input type="number" min={min} max={max} step="0.1" value={value} disabled={disabled} onChange={(event) => onChange(Math.min(max, Math.max(min, Number(event.target.value))))} />
    <span className="section-time-buttons">
      <button type="button" aria-label={`Decrease ${label.toLowerCase()} by 0.1 seconds`} disabled={disabled || value <= 0} onClick={() => adjust(-0.1)}>−</button>
      <button type="button" aria-label={`Increase ${label.toLowerCase()} by 0.1 seconds`} disabled={disabled || value >= max} onClick={() => adjust(0.1)}>+</button>
    </span>
  </span></label>;
}

function PlaybackGapIndicator({ time, start, end }: { time: number; start: number; end: number }) {
  const progress = end > start ? Math.min(100, Math.max(0, ((time - start) / (end - start)) * 100)) : 0;
  return <div className="playback-gap-indicator" role="status" aria-label={`Playback at ${formatAudioTime(time)}, outside selected sections`}>
    <span className="playback-gap-track" aria-hidden="true"><span style={{ width: `${progress}%` }} /></span>
  </div>;
}

function TrackMixer({ job, onExport }: { job: Job; onExport: () => void }) {
  const titleId = `mixer-title-${job.id}`;
  const rangeStorageKey = `audio-portal:sections:${job.id}`;
  const mixerStorageKey = `audio-portal:mixer:${job.id}`;
  const songDuration = Math.max(0, job.duration_seconds);
  const clampTime = (time: number) => Math.min(songDuration, Math.max(0, Number.isFinite(time) ? time : 0));
  const [savedMixerSettings] = useState(() => readProjectSettings(mixerStorageKey));
  const [savedRanges] = useState(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(rangeStorageKey) ?? 'null') as { ranges?: Array<{ start: number; end: number }>; fineTuning?: boolean } | null;
      if (!saved || !Array.isArray(saved.ranges)) return { ranges: [], fineTuning: false };
      const ranges = saved.ranges.slice(0, 50).filter((range) => Number.isFinite(range.start) && Number.isFinite(range.end)).map((range) => { const start = clampTime(range.start); return { start, end: Math.max(start, clampTime(range.end)) }; });
      return { ranges, fineTuning: Boolean(saved.fineTuning) };
    } catch { return { ranges: [], fineTuning: false }; }
  });
  const [enabled, setEnabled] = useState<Record<string, boolean>>(() => Object.fromEntries(STEMS.map((stem) => [stem, savedMixerSettings.tracks[stem].enabled])));
  const [gains, setGains] = useState<Record<string, number>>(() => Object.fromEntries(STEMS.map((stem) => [stem, savedMixerSettings.tracks[stem].gain])));
  const [muted, setMuted] = useState<Record<string, boolean>>(() => Object.fromEntries(STEMS.map((stem) => [stem, savedMixerSettings.tracks[stem].muted])));
  const [solo, setSolo] = useState<string | null>(savedMixerSettings.solo);
  const [playing, setPlaying] = useState<string | null>(null);
  const [mixPlaying, setMixPlaying] = useState(false);
  const [mixPlayhead, setMixPlayhead] = useState(0);
  const [mixDuration, setMixDuration] = useState(0);
  const [originalPlaying, setOriginalPlaying] = useState(false);
  const [startCueEnabled, setStartCueEnabled] = useState(savedMixerSettings.start_cue_enabled);
  const [startCueAvailable, setStartCueAvailable] = useState(false);
  const [startCueDuration, setStartCueDuration] = useState(0);
  const [startCueOffset, setStartCueOffset] = useState(savedMixerSettings.start_cue_offset);
  const [cueStarting, setCueStarting] = useState(false);
  const [previewing, setPreviewing] = useState<string | null>(null);
  const [format, setFormat] = useState(savedMixerSettings.format);
  const [fineTuning, setFineTuning] = useState(savedRanges.fineTuning);
  const [originalRanges, setOriginalRanges] = useState<Array<{ start: number; end: number }>>(savedRanges.ranges);
  const [deletedRange, setDeletedRange] = useState<{ range: { start: number; end: number }; index: number } | null>(null);
  const [showSectionInsertions, setShowSectionInsertions] = useState(false);
  const [originalAudioUrl, setOriginalAudioUrl] = useState<string | null>(null);
  const [mixPreviewSignature, setMixPreviewSignature] = useState('');
  const [previewOriginal, setPreviewOriginal] = useState(false);
  const [renderingPreview, setRenderingPreview] = useState(false);
  const [loadingOriginalAudio, setLoadingOriginalAudio] = useState(false);
  const [originalAudioError, setOriginalAudioError] = useState('');
  const [playhead, setPlayhead] = useState(0);
  const [exporting, setExporting] = useState(false);
  const [mixTransfer, setMixTransfer] = useState<TransferProgress | null>(null);
  const [exportingProject, setExportingProject] = useState(false);
  const [projectTransfer, setProjectTransfer] = useState<TransferProgress | null>(null);
  const [error, setError] = useState('');
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const mixAudioRef = useRef<HTMLAudioElement | null>(null);
  const originalAudioRef = useRef<HTMLAudioElement | null>(null);
  const startCueAudioRef = useRef<HTMLAudioElement | null>(null);
  const playbackRequestRef = useRef(0);
  const cuePlaybackBypassRef = useRef(false);
  const audioContextRef = useRef<AudioContext | null>(null);
  const previewUrlsRef = useRef(new Map<string, string>());
  const previewFetchesRef = useRef(new Map<string, Promise<string>>());
  const previewPlayersRef = useRef(new Map<string, HTMLAudioElement>());
  const previewGainsRef = useRef(new Map<string, GainNode>());
  const activePreviewModeRef = useRef<'mix' | 'edited' | 'original' | 'stem' | null>(null);
  const activePreviewMasterRef = useRef<string | null>(null);
  const previewGainSyncIntervalRef = useRef<number | null>(null);
  const previewConfigurationRef = useRef({ enabled, gains, muted, solo, fineTuning, originalRanges, previewOriginal });
  previewConfigurationRef.current = { enabled, gains, muted, solo, fineTuning, originalRanges, previewOriginal };

  useEffect(() => {
    try { localStorage.setItem(rangeStorageKey, JSON.stringify({ ranges: originalRanges, fineTuning })); } catch { /* Keep editing if browser storage is unavailable. */ }
  }, [rangeStorageKey, originalRanges, fineTuning]);
  useEffect(() => {
    const settings: ProjectSettings = {
      tracks: Object.fromEntries(STEMS.map((stem) => [stem, { enabled: enabled[stem], gain: gains[stem], muted: Boolean(muted[stem]) }])),
      solo,
      start_cue_enabled: startCueEnabled,
      start_cue_offset: startCueOffset,
      format,
    };
    try { localStorage.setItem(mixerStorageKey, JSON.stringify(settings)); } catch { /* Keep editing if browser storage is unavailable. */ }
  }, [mixerStorageKey, enabled, gains, muted, solo, startCueEnabled, startCueOffset, format]);
  const previewStems = STEMS.filter((stem) => enabled[stem] && !muted[stem] && (!solo || solo === stem));
  const previewBody = {
    stems: previewStems,
    gains: previewStems.map((stem) => gains[stem] / 100),
    format: 'mp3',
    original_ranges: fineTuning ? originalRanges : [],
  };
  const previewSignature = JSON.stringify(previewBody);
  const isCurrentMixPreview = Boolean(mixPreviewSignature && mixPreviewSignature === previewSignature);
  const needsEditedPreview = fineTuning && !previewOriginal && originalRanges.length > 0;
  const previewAudioUrl = originalAudioUrl;

  useEffect(() => {
    const cue = new Audio('/start.mp3');
    cue.preload = 'auto';
    cue.addEventListener('loadedmetadata', () => setStartCueDuration(cue.duration));
    cue.load();
    startCueAudioRef.current = cue;
    void fetch('/start.mp3', { method: 'HEAD' })
      .then((response) => setStartCueAvailable(response.ok && (response.headers.get('content-type') ?? '').startsWith('audio/')))
      .catch(() => setStartCueAvailable(false));
    return () => {
      playbackRequestRef.current += 1;
      cue.pause();
      startCueAudioRef.current = null;
    };
  }, []);

  useEffect(() => () => {
    if (previewGainSyncIntervalRef.current !== null) window.clearInterval(previewGainSyncIntervalRef.current);
    for (const player of previewPlayersRef.current.values()) player.pause();
    originalAudioRef.current?.pause();
    void audioContextRef.current?.close();
    for (const url of previewUrlsRef.current.values()) URL.revokeObjectURL(url);
  }, []);

  function cancelStartCue() {
    playbackRequestRef.current += 1;
    startCueAudioRef.current?.pause();
    if (startCueAudioRef.current) startCueAudioRef.current.currentTime = 0;
    setCueStarting(false);
  }

  async function playWithStartCue(audio: HTMLAudioElement) {
    if (!startCueEnabled) {
      await audio.play();
      return;
    }
    const cue = startCueAudioRef.current;
    if (!cue) throw new Error('Start cue is unavailable.');
    const request = ++playbackRequestRef.current;
    setCueStarting(true);
    try {
      cue.pause();
      cue.currentTime = 0;
      try {
        if (startCueOffset >= 0) {
          const cueEnded = new Promise<void>((resolve, reject) => {
            cue.addEventListener('ended', () => resolve(), { once: true });
            cue.addEventListener('error', () => reject(new Error('Could not play start.mp3.')), { once: true });
          });
          await cue.play();
          await cueEnded;
          if (startCueOffset > 0) await new Promise((resolve) => window.setTimeout(resolve, startCueOffset * 1000));
        } else {
          await cue.play();
          const untilTrackStarts = Math.max(0, cue.duration + startCueOffset);
          if (untilTrackStarts > 0) await new Promise((resolve) => window.setTimeout(resolve, untilTrackStarts * 1000));
        }
      } catch {
        throw new Error('Could not play start.mp3. Add the cue file at frontend/public/start.mp3.');
      }
      if (playbackRequestRef.current !== request) return;
      if (playbackRequestRef.current === request) {
        cuePlaybackBypassRef.current = true;
        try { await audio.play(); }
        finally { cuePlaybackBypassRef.current = false; }
      }
    } finally {
      if (playbackRequestRef.current === request) setCueStarting(false);
    }
  }

  useEffect(() => {
    if (mixPreviewSignature && mixPreviewSignature !== previewSignature && activePreviewModeRef.current) stopBrowserPreview();
  }, [mixPreviewSignature, previewSignature]);

  useEffect(() => {
    if (!fineTuning) return;
    let cancelled = false;
    setOriginalAudioError('');
    setLoadingOriginalAudio(true);
    void loadPreviewUrl('original')
      .then((url) => {
        if (cancelled) return;
        setOriginalAudioUrl(url);
        if (originalAudioRef.current && originalAudioRef.current.src !== url) {
          originalAudioRef.current.src = url;
          originalAudioRef.current.load();
        }
        setPlayhead(0);
      })
      .catch(() => {
        if (!cancelled) setOriginalAudioError('Original audio preview is unavailable.');
      })
      .finally(() => {
        if (!cancelled) setLoadingOriginalAudio(false);
      });
    return () => {
      cancelled = true;
      originalAudioRef.current?.pause();
    };
  }, [fineTuning, job.id, job.access_token]);

  async function loadPreviewUrl(name: string): Promise<string> {
    const cached = previewUrlsRef.current.get(name);
    if (cached) return cached;
    const pending = previewFetchesRef.current.get(name);
    if (pending) return pending;
    const request = (async () => {
      const response = await fetch(`/api/jobs/${job.id}/previews/${name}.mp3`, {
        headers: { 'X-Job-Token': job.access_token },
        cache: 'force-cache',
      });
      if (!response.ok) throw new Error(`${name === 'original' ? 'Original audio' : 'Stem'} preview is unavailable.`);
      const url = URL.createObjectURL(await response.blob());
      previewUrlsRef.current.set(name, url);
      return url;
    })();
    previewFetchesRef.current.set(name, request);
    try { return await request; }
    finally { previewFetchesRef.current.delete(name); }
  }

  async function getPreviewPlayer(name: string): Promise<HTMLAudioElement> {
    const cached = previewPlayersRef.current.get(name);
    if (cached) return cached;
    const url = await loadPreviewUrl(name);
    const player = name === 'original' ? originalAudioRef.current : new Audio();
    if (!player) throw new Error('The original preview player is unavailable.');
    player.preload = 'auto';
    player.volume = 1;
    player.muted = false;
    if (player.src !== url) {
      player.src = url;
      player.load();
    }
    const context = audioContextRef.current ?? new AudioContext();
    audioContextRef.current = context;
    const source = context.createMediaElementSource(player);
    const gainNode = context.createGain();
    source.connect(gainNode).connect(context.destination);
    previewPlayersRef.current.set(name, player);
    previewGainsRef.current.set(name, gainNode);
    player.addEventListener('timeupdate', () => {
      if (activePreviewMasterRef.current !== name) return;
      const time = player.currentTime;
      const mode = activePreviewModeRef.current;
      if (mode === 'mix') setMixPlayhead(time);
      if (mode === 'mix' || mode === 'edited' || mode === 'original') setPlayhead(time);
      syncPreviewGains(time);
    });
    player.addEventListener('ended', () => {
      if (activePreviewMasterRef.current === name) stopBrowserPreview();
    });
    return player;
  }

  function syncPreviewGains(time?: number) {
    const config = previewConfigurationRef.current;
    const mode = activePreviewModeRef.current;
    if (!mode) return;
    const master = activePreviewMasterRef.current;
    const currentTime = time ?? (master ? previewPlayersRef.current.get(master)?.currentTime : 0) ?? 0;
    const inOriginalRange = config.fineTuning && config.originalRanges.some((range) => currentTime >= range.start && currentTime < range.end);
    const originalIsActive = mode === 'original' || ((mode === 'mix' || mode === 'edited') && (config.previewOriginal || inOriginalRange));
    const context = audioContextRef.current;
    if (!context) return;
    for (const [name, node] of previewGainsRef.current) {
      let targetGain = 0;
      if (name === 'original') {
        targetGain = originalIsActive ? 1 : 0;
      } else if (mode === 'stem') {
        targetGain = name === master ? (config.muted[name] ? 0 : config.gains[name] / 100) : 0;
      } else {
        const selected = config.enabled[name] && !config.muted[name] && (!config.solo || config.solo === name);
        targetGain = !originalIsActive && selected ? config.gains[name] / 100 : 0;
      }
      node.gain.setTargetAtTime(targetGain, context.currentTime, 0.008);
    }
  }

  function stopBrowserPreview() {
    if (previewGainSyncIntervalRef.current !== null) {
      window.clearInterval(previewGainSyncIntervalRef.current);
      previewGainSyncIntervalRef.current = null;
    }
    playbackRequestRef.current += 1;
    startCueAudioRef.current?.pause();
    setCueStarting(false);
    activePreviewModeRef.current = null;
    activePreviewMasterRef.current = null;
    for (const player of previewPlayersRef.current.values()) player.pause();
    const originalGain = previewGainsRef.current.get('original');
    if (originalGain && audioContextRef.current) originalGain.gain.setTargetAtTime(1, audioContextRef.current.currentTime, 0.008);
    setMixPlaying(false);
    setOriginalPlaying(false);
    setPlaying(null);
  }

  function seekBrowserPreview(time: number) {
    for (const player of previewPlayersRef.current.values()) {
      try { player.currentTime = time; } catch { /* The media element may not have loaded metadata yet. */ }
    }
    setPlayhead(time);
    setMixPlayhead(time);
    syncPreviewGains(time);
  }

  async function waitForPreviewAudio(player: HTMLAudioElement) {
    if (player.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA) return;
    await new Promise<void>((resolve, reject) => {
      const timer = window.setTimeout(() => finish(new Error('Preview audio took too long to load.')), 30000);
      const finish = (error?: Error) => {
        window.clearTimeout(timer);
        player.removeEventListener('canplay', ready);
        player.removeEventListener('error', failed);
        if (error) reject(error);
        else resolve();
      };
      const ready = () => finish();
      const failed = () => finish(new Error('Preview audio could not be decoded by this browser.'));
      player.addEventListener('canplay', ready, { once: true });
      player.addEventListener('error', failed, { once: true });
    });
  }

  async function preview(stem: string) {
    setError('');
    if (activePreviewModeRef.current === 'stem' && activePreviewMasterRef.current === stem) {
      stopBrowserPreview();
      return;
    }
    if (cueStarting) cancelStartCue();
    stopBrowserPreview();
    setPreviewing(stem);
    try {
      const context = audioContextRef.current ?? new AudioContext();
      audioContextRef.current = context;
      await context.resume();
      const player = await getPreviewPlayer(stem);
      await waitForPreviewAudio(player);
      player.currentTime = 0;
      activePreviewModeRef.current = 'stem';
      activePreviewMasterRef.current = stem;
      audioRef.current = player;
      syncPreviewGains(0);
      await playWithStartCue(player);
      setPlaying(stem);
    } catch (reason) {
      stopBrowserPreview();
      setError(reason instanceof Error ? reason.message : 'Stem preview is unavailable.');
    } finally {
      setPreviewing(null);
    }
  }

  function changeGain(stem: string, value: number) {
    setGains((current) => ({ ...current, [stem]: value }));
    if (playing === stem) {
      const node = previewGainsRef.current.get(stem);
      if (node && audioContextRef.current) node.gain.setTargetAtTime(value / 100, audioContextRef.current.currentTime, 0.008);
    }
    syncPreviewGains();
  }

  async function prepareMixedPreview(editedMode = false) {
    if (renderingPreview) return;
    if (previewOriginal && !editedMode) return;
    const nextMode = editedMode ? 'edited' : 'mix';
    if (activePreviewModeRef.current === nextMode && (mixPlaying || originalPlaying)) {
      stopBrowserPreview();
      return;
    }
    if (previewStems.length === 0) {
      setError('Enable at least one track to preview the mix.');
      return;
    }
    if (editedMode && !fineTuning) return;
    setError('');
    setRenderingPreview(true);
    try {
      const context = audioContextRef.current ?? new AudioContext();
      audioContextRef.current = context;
      await context.resume();
      const names = [...previewStems, ...(fineTuning ? ['original'] : [])];
      if (editedMode && !names.includes('original')) names.push('original');
      const players = await Promise.all(names.map((name) => getPreviewPlayer(name)));
      await Promise.all(players.map(waitForPreviewAudio));
      const startTime = editedMode ? playhead : nextMode === 'mix' && isCurrentMixPreview ? mixPlayhead : 0;
      for (const player of players) {
        player.pause();
        if (Math.abs(player.currentTime - startTime) > 0.05) player.currentTime = startTime;
      }
      const masterName = nextMode === 'edited' ? 'original' : previewStems[0];
      const master = previewPlayersRef.current.get(masterName);
      if (!master) throw new Error('Could not start the browser mix preview.');
      activePreviewModeRef.current = nextMode;
      activePreviewMasterRef.current = masterName;
      mixAudioRef.current = master;
      if (previewGainSyncIntervalRef.current !== null) window.clearInterval(previewGainSyncIntervalRef.current);
      previewGainSyncIntervalRef.current = window.setInterval(() => {
        const activeMaster = activePreviewMasterRef.current;
        const activePlayer = activeMaster ? previewPlayersRef.current.get(activeMaster) : null;
        if (activePlayer) syncPreviewGains(activePlayer.currentTime);
      }, 40);
      setMixPreviewSignature(previewSignature);
      setMixDuration(songDuration);
      setMixPlayhead(startTime);
      setPlayhead(startTime);
      syncPreviewGains(startTime);
      const others = players.filter((player) => player !== master);
      await playWithStartCue(master);
      cuePlaybackBypassRef.current = true;
      try { await Promise.all(others.map((player) => player.play())); }
      finally { cuePlaybackBypassRef.current = false; }
      setMixPlaying(nextMode === 'mix');
      setOriginalPlaying(nextMode === 'edited');
    } catch (reason) {
      stopBrowserPreview();
      setError(reason instanceof Error ? reason.message : 'Browser mix preview could not be played.');
    } finally {
      setRenderingPreview(false);
    }
  }

  useEffect(() => {
    if (activePreviewModeRef.current) syncPreviewGains();
  }, [enabled, gains, muted, solo, fineTuning, originalRanges, previewOriginal]);

  async function exportMix() {
    setError('');
    const selected = STEMS.filter((stem) => enabled[stem] && !muted[stem] && (!solo || solo === stem));
    if (selected.length === 0) {
      setError('Enable at least one track to export a mix.');
      return;
    }
    setExporting(true);
    setMixTransfer({ stage: 'processing', loaded: 0, speed: 0, label: 'Preparing output file' });
    try {
      const { blob, filename } = await postBlobWithProgress(`/api/jobs/${job.id}/mix`, job.access_token, { stems: selected, gains: selected.map((stem) => gains[stem] / 100), format, original_ranges: fineTuning ? originalRanges : [], start_cue: startCueEnabled, start_cue_offset: startCueOffset }, 'Downloading output file', setMixTransfer);
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      const sourceName = job.source_type === 'upload' ? job.filename.replace(/\.[^.]+$/, '') : job.filename;
      const safeSourceName = sourceName.replace(/[\\/:*?"<>|\u0000-\u001f]/g, '_').trim().replace(/[. ]+$/, '') || 'audio';
      link.download = filename || `${safeSourceName} Mix.${format}`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Mix export failed.');
    } finally {
      setExporting(false);
      setMixTransfer(null);
      onExport();
    }
  }

  async function exportProject() {
    setError('');
    setExportingProject(true);
    setProjectTransfer({ stage: 'processing', loaded: 0, speed: 0, label: 'Preparing project archive' });
    const mixerSettings: ProjectSettings = {
      tracks: Object.fromEntries(STEMS.map((stem) => [stem, { enabled: enabled[stem], gain: gains[stem], muted: Boolean(muted[stem]) }])),
      solo,
      start_cue_enabled: startCueEnabled,
      start_cue_offset: startCueOffset,
      format,
    };
    try {
      const { blob } = await postBlobWithProgress(`/api/jobs/${job.id}/project`, job.access_token, { fine_tuning: fineTuning, sections: originalRanges, mixer_settings: mixerSettings }, 'Downloading project archive', setProjectTransfer);
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      const safeName = job.filename.replace(/\.[^.]+$/, '').replace(/[\\/:*?"<>|\u0000-\u001f]/g, '_').trim().replace(/[. ]+$/, '') || 'audio-project';
      link.download = `${safeName}.greeshmam.zip`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Project export failed.');
    } finally {
      setExportingProject(false);
      setProjectTransfer(null);
    }
  }

  return (
    <section className="mixer-section" aria-labelledby={titleId}>
      <div className="section-heading">
        <div><p className="section-index">03 — MIX</p><h2 id={titleId}>Six stems</h2></div>
        <div className="mixer-project-actions"><span className="formats">PREVIEW · BALANCE · EXPORT</span><button className="project-export-button" type="button" disabled={exportingProject} onClick={() => void exportProject()}>{exportingProject ? <LoaderCircle className="spin" size={14} /> : <Download size={14} />}{exportingProject ? 'Preparing project…' : 'Export project'}</button></div>
      </div>
      {projectTransfer && <TransferIndicator progress={projectTransfer} />}
      <div className="mixer-list">
        {STEMS.map((stem, index) => (
          <div className={`mixer-track${enabled[stem] ? '' : ' is-disabled'}`} key={stem}>
            <label className="track-enable" aria-label={`Enable ${stem}`}>
              <input type="checkbox" checked={enabled[stem]} disabled={renderingPreview} onChange={(event) => {
                setEnabled((current) => ({ ...current, [stem]: event.target.checked }));
                if (!event.target.checked && playing === stem) {
                  audioRef.current?.pause();
                  setPlaying(null);
                }
              }} />
            </label>
            <span className={`track-number track-number-${index}`}>{String(index + 1).padStart(2, '0')}</span>
            <div className="mixer-track-name"><h3>{stem}</h3><span>{muted[stem] ? 'MUTED' : solo === stem ? 'SOLO' : 'READY'}</span></div>
            <button className="icon-button preview-button" type="button" title={playing === stem ? `Pause ${stem}` : `Preview ${stem}`} aria-label={playing === stem ? `Pause ${stem}` : `Preview ${stem}`} disabled={renderingPreview || !enabled[stem] || previewing === stem} onClick={() => cueStarting ? cancelStartCue() : void preview(stem)}>
              {previewing === stem || cueStarting ? <LoaderCircle className="spin" size={16} /> : playing === stem ? <Pause size={16} /> : <Play size={16} />}
            </button>
            <label className="gain-control"><Volume2 size={15} /><input type="range" min="0" max="150" value={gains[stem]} disabled={renderingPreview} aria-label={`${stem} volume ${gains[stem]} percent`} onChange={(event) => changeGain(stem, Number(event.target.value))} /><span>{gains[stem]}%</span></label>
            <button className={`text-toggle${solo === stem ? ' is-active' : ''}`} type="button" disabled={renderingPreview} aria-pressed={solo === stem} onClick={() => setSolo((current) => current === stem ? null : stem)}>SOLO</button>
            <button className={`text-toggle${muted[stem] ? ' is-active' : ''}`} type="button" disabled={renderingPreview} aria-pressed={Boolean(muted[stem])} onClick={() => {
              const nextMuted = !muted[stem];
              setMuted((current) => ({ ...current, [stem]: nextMuted }));
              if (playing === stem && audioRef.current) audioRef.current.muted = nextMuted;
            }}>MUTE</button>
          </div>
        ))}
      </div>
      <div className="start-cue-controls">
        <label><input type="checkbox" checked={startCueEnabled} disabled={renderingPreview || !startCueAvailable} onChange={(event) => setStartCueEnabled(event.target.checked)} /> Play start cue before previews</label>
        <div className="start-cue-adjust" aria-label="Adjust start cue offset from cue end">
          <button type="button" aria-label="Decrease cue offset by 0.1 seconds" disabled={!startCueEnabled || startCueOffset <= -startCueDuration} onClick={() => setStartCueOffset((offset) => Math.max(-startCueDuration, Math.round((offset - 0.1) * 10) / 10))}>−</button>
          <span>{startCueOffset > 0 ? '+' : ''}{startCueOffset.toFixed(1)}s</span>
          <button type="button" aria-label="Increase cue offset by 0.1 seconds" disabled={!startCueEnabled} onClick={() => setStartCueOffset((offset) => Math.round((offset + 0.1) * 10) / 10)}>+</button>
          <small>0.1-second steps</small>
        </div>
        <small className="start-cue-help">Negative values start the track before the cue finishes.</small>
        {!startCueAvailable && <small className="start-cue-unavailable">Add start.mp3 to frontend/public/ to enable this cue.</small>}
      </div>
      <div className="export-row">
        <p>Selected tracks retain their original timing.</p>
        <button className="export-button" type="button" aria-pressed={mixPlaying} disabled={renderingPreview || exporting || previewStems.length === 0} onClick={() => {
          if (cueStarting) { cancelStartCue(); return; }
          if (mixPlaying) stopBrowserPreview();
          else void prepareMixedPreview(false);
        }}>{renderingPreview ? <LoaderCircle className="spin" size={15} /> : mixPlaying ? <Pause size={15} /> : <Play size={15} />}{renderingPreview ? 'Loading preview audio…' : cueStarting ? 'Cancel cue' : mixPlaying ? 'Pause mix' : isCurrentMixPreview ? 'Play mix' : 'Preview mix'}</button>
        <label className="format-select"><span>FORMAT</span><select value={format} onChange={(event) => setFormat(event.target.value)}><option value="wav">WAV</option><option value="mp3">MP3</option><option value="flac">FLAC</option></select></label>
        <button className="export-button" type="button" disabled={exporting || renderingPreview} onClick={() => void exportMix()}>{exporting ? <LoaderCircle className="spin" size={15} /> : <Download size={15} />}{exporting ? 'Rendering…' : 'Export mix'}</button>
      </div>
      {mixTransfer && <TransferIndicator progress={mixTransfer} />}
      {isCurrentMixPreview && mixDuration > 0 && <div className="mix-playback-progress">
        <span>{formatAudioTime(mixPlayhead)}</span>
        <input
          type="range"
          min="0"
          max={mixDuration}
          step="0.1"
          value={Math.min(mixPlayhead, mixDuration)}
          aria-label="Mix preview playback position"
          onChange={(event) => {
            const time = Number(event.target.value);
            seekBrowserPreview(time);
          }}
        />
        <span>{formatAudioTime(mixDuration)}</span>
      </div>}
      <div className="fine-tune-toggle">
        <label>
          <input type="checkbox" checked={fineTuning} disabled={renderingPreview} onChange={(event) => {
            if (activePreviewModeRef.current) stopBrowserPreview();
            setPlayhead(0);
            setMixPreviewSignature('');
            setFineTuning(event.target.checked);
          }} />
          <span>Fine tune original audio</span>
          <span className="fine-tune-description">Restore the source audio in selected sections</span>
        </label>
      </div>
      {fineTuning && <div className="fine-tune-panel">
        <p>Press play to preview the edited mix: selected ranges use the original audio, and the rest follows the stem controls.</p>
        <label className="original-preview-toggle">
          <input type="checkbox" checked={previewOriginal} disabled={renderingPreview} onChange={(event) => setPreviewOriginal(event.target.checked)} />
          Listen to unedited original while finding another section
        </label>
        <div className="original-audio-preview">
          <audio
            ref={originalAudioRef}
            src={previewAudioUrl ?? undefined}
            controls={!needsEditedPreview}
            preload="metadata"
            hidden={!originalAudioUrl}
            onPlay={(event) => {
              if (startCueEnabled && !cuePlaybackBypassRef.current) {
                event.currentTarget.pause();
                void playWithStartCue(event.currentTarget).catch((reason) => setError(reason instanceof Error ? reason.message : 'Could not play the start cue.'));
              } else setOriginalPlaying(true);
            }}
            onPause={() => setOriginalPlaying(false)}
            onEnded={() => setOriginalPlaying(false)}
            onTimeUpdate={(event) => setPlayhead(event.currentTarget.currentTime)}
            onLoadedMetadata={(event) => {
              const audio = event.currentTarget;
              const restoreTime = clampTime(playhead);
              if (restoreTime > 0 && Math.abs(audio.currentTime - restoreTime) > 0.5) {
                audio.currentTime = Math.min(restoreTime, Math.max(0, audio.duration - 0.05));
              }
              setPlayhead(audio.currentTime);
            }}
          />
        </div>
        {originalAudioUrl && needsEditedPreview && <div className="edited-preview-dock">
            <button className="export-button" type="button" aria-label={cueStarting ? 'Cancel start cue' : originalPlaying ? 'Pause edited mix' : isCurrentMixPreview ? 'Play edited mix' : 'Prepare edited preview'} disabled={renderingPreview || !originalAudioUrl} onClick={() => {
              const audio = originalAudioRef.current;
              if (!audio) return;
              if (cueStarting) { cancelStartCue(); return; }
              if (originalPlaying) stopBrowserPreview();
              else void prepareMixedPreview(true);
            }}>{renderingPreview || cueStarting ? <LoaderCircle className="spin" size={15} /> : originalPlaying ? <Pause size={15} /> : <Play size={15} />}{renderingPreview ? 'Loading preview audio…' : cueStarting ? 'Cancel start cue' : originalPlaying ? 'Pause edited mix' : isCurrentMixPreview ? 'Play edited mix' : 'Preview edited mix'}</button>
            <div className="audio-timeline">
              <span>{formatAudioTime(playhead)}</span>
              <input
                type="range"
                min="0"
                max={songDuration}
                step="0.1"
                value={clampTime(playhead)}
                aria-label="Original audio timeline"
                onChange={(event) => {
                  const time = clampTime(Number(event.target.value));
                  if (activePreviewModeRef.current) seekBrowserPreview(time);
                  else {
                    if (originalAudioRef.current) originalAudioRef.current.currentTime = time;
                    setPlayhead(time);
                  }
                }}
              />
              <span>{formatAudioTime(songDuration)}</span>
            </div>
        </div>}
        {originalAudioUrl && !needsEditedPreview && <div className="audio-timeline">
            <span>{formatAudioTime(playhead)}</span>
            <input
              type="range"
              min="0"
              max={songDuration}
              step="0.1"
              value={clampTime(playhead)}
              aria-label="Original audio timeline"
              onChange={(event) => {
                const time = clampTime(Number(event.target.value));
                if (activePreviewModeRef.current) seekBrowserPreview(time);
                else {
                  if (originalAudioRef.current) originalAudioRef.current.currentTime = time;
                  setPlayhead(time);
                }
              }}
            />
            <span>{formatAudioTime(songDuration)}</span>
        </div>}
        {renderingPreview && <p role="status">Loading low-memory preview audio into your browser…</p>}
        {loadingOriginalAudio && <p>Loading original audio preview…</p>}
        {originalAudioError && <p className="fine-tune-error" role="alert">{originalAudioError}</p>}
        {originalRanges.length === 0 && <p>Add a section, then use the audio timeline to choose its start and end.</p>}
        {originalRanges.length > 0 && playhead < originalRanges[0].start && <PlaybackGapIndicator time={playhead} start={0} end={originalRanges[0].start} />}
        {originalRanges.length === 1 && <button className="add-range-button" type="button" disabled={renderingPreview || originalRanges.length >= 50 || songDuration <= 0} onClick={() => setOriginalRanges((current) => [{ start: 0, end: Math.min(songDuration, Math.max(0.1, Math.min(60, current[0]?.start ?? songDuration))) }, ...current])}><Plus size={14} /> Add section above</button>}
        {originalRanges.map((range, index) => {
          const isPlayingRange = playhead >= range.start && playhead < range.end;
          const rangeProgress = range.end > range.start ? Math.min(100, Math.max(0, ((playhead - range.start) / (range.end - range.start)) * 100)) : 0;
          return <Fragment key={`${range.start}-${range.end}-${index}`}>
          <div className={`fine-tune-range${isPlayingRange ? ' is-playing' : ''}`} style={isPlayingRange ? { '--section-progress': `${rangeProgress}%` } as CSSProperties : undefined}>
          <SectionTimeInput label="START" value={range.start} max={range.end} disabled={renderingPreview} onChange={(value) => setOriginalRanges((current) => current.map((item, row) => row === index ? { ...item, start: Math.min(value, item.end) } : item))} />
          <button className="mark-time-button" type="button" aria-label={`Set section ${index + 1} start to current playback time`} disabled={!originalAudioUrl || renderingPreview} onClick={() => setOriginalRanges((current) => current.map((item, row) => row === index ? { ...item, start: Math.min(item.end, clampTime(Math.round(playhead * 10) / 10)) } : item))}>Set start here</button>
          <SectionTimeInput label="END" value={range.end} min={range.start} max={songDuration} disabled={renderingPreview} onChange={(value) => setOriginalRanges((current) => current.map((item, row) => row === index ? { ...item, end: Math.max(value, item.start) } : item))} />
          <button className="mark-time-button" type="button" aria-label={`Set section ${index + 1} end to current playback time`} disabled={!originalAudioUrl || renderingPreview} onClick={() => setOriginalRanges((current) => current.map((item, row) => row === index ? { ...item, end: Math.max(item.start, clampTime(Math.round(playhead * 10) / 10)) } : item))}>Set end here</button>
          <button className="text-toggle" type="button" disabled={renderingPreview} aria-label={`Remove section ${index + 1}`} onClick={() => { setDeletedRange({ range, index }); setOriginalRanges((current) => current.filter((_, row) => row !== index)); }}>REMOVE</button>
          </div>
          {index < originalRanges.length - 1 && range.end < originalRanges[index + 1].start && playhead >= range.end && playhead < originalRanges[index + 1].start && <PlaybackGapIndicator time={playhead} start={range.end} end={originalRanges[index + 1].start} />}
          {showSectionInsertions && index < originalRanges.length - 1 && <button className="add-range-button insert-range-button" type="button" disabled={renderingPreview || originalRanges.length >= 50 || range.end >= songDuration} onClick={() => setOriginalRanges((current) => { const start = current[index].end; return [...current.slice(0, index + 1), { start, end: Math.min(start + 60, songDuration) }, ...current.slice(index + 1)]; })}><Plus size={14} /> Add section here</button>}
        </Fragment>;
        })}
        {originalRanges.length > 0 && playhead >= originalRanges[originalRanges.length - 1].end && playhead <= songDuration && originalRanges[originalRanges.length - 1].end < songDuration && <PlaybackGapIndicator time={playhead} start={originalRanges[originalRanges.length - 1].end} end={songDuration} />}
        {deletedRange && <button className="add-range-button" type="button" disabled={renderingPreview || originalRanges.length >= 50} onClick={() => { const restored = deletedRange; setDeletedRange(null); setOriginalRanges((current) => [...current.slice(0, restored.index), restored.range, ...current.slice(restored.index)]); }}>Undo delete section</button>}
        {originalRanges.length > 1 && <button className="add-range-button" type="button" aria-expanded={showSectionInsertions} disabled={renderingPreview} onClick={() => setShowSectionInsertions((visible) => !visible)}><Plus size={14} /> {showSectionInsertions ? 'Hide section insertion points' : 'Add section between sections'}</button>}
        <button className="add-range-button" type="button" disabled={renderingPreview || originalRanges.length >= 50 || (originalRanges.at(-1)?.end ?? 0) >= songDuration} onClick={() => setOriginalRanges((current) => {
          const start = current.at(-1)?.end ?? 0;
          return [...current, { start, end: Math.min(start + 60, songDuration) }];
        })}><Plus size={14} /> Add section</button>
      </div>}
      {fineTuning && originalAudioUrl && createPortal(<div className="floating-playback-time" role="status" aria-live="off">
        <span>{originalPlaying ? 'PLAYING' : 'PLAYHEAD'}</span>
        <strong>{formatAudioTime(playhead)}</strong>
      </div>, document.body)}
      {error && <div className="feedback error" role="alert"><X size={16} />{error}</div>}
    </section>
  );
}
