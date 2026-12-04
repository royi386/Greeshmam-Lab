import { useEffect, useRef, useState } from 'react';
import { AudioLines, Check, Clock3, Download, FileAudio2, Headphones, Link2, LoaderCircle, Music2, Pause, Play, Plus, Radio, Smartphone, Upload, Volume2, X } from 'lucide-react';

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
};

const MAX_FILE_BYTES = 400 * 1024 * 1024;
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

function formatEta(seconds: number | null | undefined) {
  if (seconds == null || seconds <= 0) return 'starting shortly';
  if (seconds < 60) return 'under a minute';
  const minutes = Math.ceil(seconds / 60);
  if (minutes < 60) return `about ${minutes} min`;
  return `about ${Math.floor(minutes / 60)} hr ${minutes % 60} min`;
}

export default function App() {
  const inputRef = useRef<HTMLInputElement>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [isDragging, setIsDragging] = useState(false);
  const [isUploading, setIsUploading] = useState(false);
  const [sourceMode, setSourceMode] = useState<'file' | 'youtube'>('youtube');
  const [youtubeUrl, setYoutubeUrl] = useState('');
  const [error, setError] = useState('');
  const [installPrompt, setInstallPrompt] = useState<InstallPromptEvent | null>(null);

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

  async function installApp() {
    if (!installPrompt) return;
    await installPrompt.prompt();
    const choice = await installPrompt.userChoice;
    if (choice.outcome === 'accepted') setInstallPrompt(null);
  }

  useEffect(() => {
    if (!job || ['failed', 'completed'].includes(job.status)) return;
    const activeJob = job;
    const controller = new AbortController();
    async function followEvents() {
      while (!controller.signal.aborted) {
        try {
          const response = await fetch(`/api/jobs/${activeJob.id}/events`, {
            headers: { 'X-Job-Token': activeJob.access_token },
            signal: controller.signal,
          });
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
              setJob((current) => current?.id === activeJob.id ? { ...current, ...status } : current);
              if (['failed', 'completed', 'cancelled'].includes(status.status)) return;
            }
          }
        } catch {
          if (controller.signal.aborted) return;
        }
        await new Promise((resolve) => window.setTimeout(resolve, 700));
      }
    }
    void followEvents();
    return () => controller.abort();
  }, [job?.id, job?.status]);

  async function submitFile(file?: File) {
    if (!file) return;
    setError('');
    if (file.size > MAX_FILE_BYTES) {
      setError('This file exceeds the current 400 MB upload limit.');
      return;
    }
    setIsUploading(true);
    setJob(null);
    const body = new FormData();
    body.append('file', file);
    try {
      const response = await fetch('/api/jobs', { method: 'POST', body });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? 'Upload could not be completed.');
      setJob(result as Job);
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
    setJob(null);
    try {
      const response = await fetch('/api/jobs/youtube', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? 'YouTube URL could not be queued.');
      setJob(result as Job);
      setYoutubeUrl('');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'YouTube URL could not be queued.');
    } finally {
      setIsUploading(false);
    }
  }

  return (
    <main className="workspace">
      <header className="topbar">
        <a className="brand" href="#home" aria-label="Stemroom home">
          <span className="brand-mark"><AudioLines size={18} strokeWidth={2.2} /></span>
          <span>stemroom<span className="brand-period">.</span></span>
        </a>
        <div className="topbar-right">
          {installPrompt && <button className="install-button" type="button" onClick={() => void installApp()}><Smartphone size={14} /> Install app</button>}
          <span className="service-dot" />LOCAL WORKSPACE
        </div>
      </header>

      <section className="intro" id="home">
        <div className="eyebrow"><span className="eyebrow-line" /> AUDIO WORKSPACE <span className="eyebrow-index">01 / INTAKE</span></div>
        <h1>Make room<br /><span>for every</span> part.</h1>
        <p className="intro-copy">Separate a mix into the details that make it yours.</p>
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
          <div><p className="section-index">02 — SESSION</p><h2 id="session-title">Current session</h2></div>
          <span className="session-count">{job ? '01' : '00'} <span>/ 01</span></span>
        </div>
        {!job && !isUploading && (
          <div className="empty-session">
            <div className="empty-glyph"><Music2 size={20} /></div>
            <div><h3>No audio in this session</h3><p>Your next track will appear here.</p></div>
            <span className="empty-rule" />
            <span className="empty-state">WAITING</span>
          </div>
        )}
        {isUploading && (
          <div className="empty-session loading-session"><div className="empty-glyph"><LoaderCircle className="spin" size={20} /></div><div><h3>Validating your file</h3><p>Large uploads can take a little while.</p></div><span className="empty-rule" /><span className="empty-state">UPLOAD</span></div>
        )}
        {job && (
          <article className="job-row">
            <div className="track-icon"><FileAudio2 size={19} /></div>
            <div className="job-main"><h3>{job.filename}</h3><p>{job.source_type === 'youtube' ? (job.duration_seconds ? formatDuration(job.duration_seconds) : 'YouTube source') : `${formatDuration(job.duration_seconds)} · ${formatBytes(job.size_bytes)}`}</p></div>
            <div className={`job-status ${job.status}`}>
              {job.status === 'failed' ? <X size={14} /> : job.status === 'completed' ? <Check size={14} /> : job.status === 'processing' ? <LoaderCircle className="spin" size={14} /> : <Clock3 size={14} />}
              {job.status.toUpperCase()}
            </div>
            <button className="remove-button" type="button" aria-label="Dismiss this session" onClick={() => setJob(null)}><X size={16} /></button>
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
        )}
      </section>

      {job?.status === 'completed' && <TrackMixer key={job.id} job={job} />}

      <footer className="footer">
        <span><Headphones size={14} /> TOKEN-GATED JOBS</span>
        <span>FILES AUTO-REMOVE AFTER 24 HOURS</span>
        <span className="footer-version"><Radio size={13} /> STUDIO 01</span>
      </footer>
    </main>
  );
}

function TrackMixer({ job }: { job: Job }) {
  const [enabled, setEnabled] = useState<Record<string, boolean>>(() => Object.fromEntries(STEMS.map((stem) => [stem, true])));
  const [gains, setGains] = useState<Record<string, number>>(() => Object.fromEntries(STEMS.map((stem) => [stem, 100])));
  const [muted, setMuted] = useState<Record<string, boolean>>({});
  const [solo, setSolo] = useState<string | null>(null);
  const [playing, setPlaying] = useState<string | null>(null);
  const [previewing, setPreviewing] = useState<string | null>(null);
  const [format, setFormat] = useState('wav');
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState('');
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const audioUrlRef = useRef<string | null>(null);
  const audioContextRef = useRef<AudioContext | null>(null);
  const gainNodeRef = useRef<GainNode | null>(null);

  useEffect(() => () => {
    audioRef.current?.pause();
    void audioContextRef.current?.close();
    if (audioUrlRef.current) URL.revokeObjectURL(audioUrlRef.current);
  }, []);

  async function preview(stem: string) {
    setError('');
    if (playing === stem && audioRef.current) {
      audioRef.current.pause();
      setPlaying(null);
      return;
    }
    audioRef.current?.pause();
    if (audioUrlRef.current) URL.revokeObjectURL(audioUrlRef.current);
    setPreviewing(stem);
    try {
      const response = await fetch(`/api/jobs/${job.id}/stems/${stem}.wav`, {
        headers: { 'X-Job-Token': job.access_token },
      });
      if (!response.ok) throw new Error('Stem preview is unavailable.');
      const url = URL.createObjectURL(await response.blob());
      audioUrlRef.current = url;
      const audio = new Audio(url);
      audio.muted = Boolean(muted[stem]);
      const context = audioContextRef.current ?? new AudioContext();
      audioContextRef.current = context;
      await context.resume();
      const source = context.createMediaElementSource(audio);
      const gainNode = context.createGain();
      gainNode.gain.value = gains[stem] / 100;
      source.connect(gainNode).connect(context.destination);
      gainNodeRef.current = gainNode;
      audioRef.current = audio;
      audio.onended = () => setPlaying(null);
      await audio.play();
      setPlaying(stem);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Stem preview is unavailable.');
    } finally {
      setPreviewing(null);
    }
  }

  function changeGain(stem: string, value: number) {
    setGains((current) => ({ ...current, [stem]: value }));
    if (playing === stem && gainNodeRef.current) gainNodeRef.current.gain.value = value / 100;
  }

  async function exportMix() {
    setError('');
    const selected = STEMS.filter((stem) => enabled[stem] && !muted[stem] && (!solo || solo === stem));
    if (selected.length === 0) {
      setError('Enable at least one track to export a mix.');
      return;
    }
    setExporting(true);
    try {
      const response = await fetch(`/api/jobs/${job.id}/mix`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Job-Token': job.access_token },
        body: JSON.stringify({ stems: selected, gains: selected.map((stem) => gains[stem] / 100), format }),
      });
      if (!response.ok) {
        const detail = await response.json();
        throw new Error(detail.detail ?? 'Mix export failed.');
      }
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement('a');
      link.href = url;
      const sourceName = job.source_type === 'upload' ? job.filename.replace(/\.[^.]+$/, '') : job.filename;
      const safeSourceName = sourceName.replace(/[\\/:*?"<>|\u0000-\u001f]/g, '_').trim().replace(/[. ]+$/, '') || 'audio';
      link.download = response.headers.get('X-Export-Filename') || `${safeSourceName} Mix.${format}`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Mix export failed.');
    } finally {
      setExporting(false);
    }
  }

  return (
    <section className="mixer-section" aria-labelledby="mixer-title">
      <div className="section-heading">
        <div><p className="section-index">03 — MIX</p><h2 id="mixer-title">Six stems</h2></div>
        <span className="formats">PREVIEW · BALANCE · EXPORT</span>
      </div>
      <div className="mixer-list">
        {STEMS.map((stem, index) => (
          <div className={`mixer-track${enabled[stem] ? '' : ' is-disabled'}`} key={stem}>
            <label className="track-enable" aria-label={`Enable ${stem}`}>
              <input type="checkbox" checked={enabled[stem]} onChange={(event) => {
                setEnabled((current) => ({ ...current, [stem]: event.target.checked }));
                if (!event.target.checked && playing === stem) {
                  audioRef.current?.pause();
                  setPlaying(null);
                }
              }} />
            </label>
            <span className={`track-number track-number-${index}`}>{String(index + 1).padStart(2, '0')}</span>
            <div className="mixer-track-name"><h3>{stem}</h3><span>{muted[stem] ? 'MUTED' : solo === stem ? 'SOLO' : 'READY'}</span></div>
            <button className="icon-button preview-button" type="button" title={playing === stem ? `Pause ${stem}` : `Preview ${stem}`} aria-label={playing === stem ? `Pause ${stem}` : `Preview ${stem}`} disabled={!enabled[stem] || previewing === stem} onClick={() => void preview(stem)}>
              {previewing === stem ? <LoaderCircle className="spin" size={16} /> : playing === stem ? <Pause size={16} /> : <Play size={16} />}
            </button>
            <label className="gain-control"><Volume2 size={15} /><input type="range" min="0" max="150" value={gains[stem]} aria-label={`${stem} volume ${gains[stem]} percent`} onChange={(event) => changeGain(stem, Number(event.target.value))} /><span>{gains[stem]}%</span></label>
            <button className={`text-toggle${solo === stem ? ' is-active' : ''}`} type="button" aria-pressed={solo === stem} onClick={() => setSolo((current) => current === stem ? null : stem)}>SOLO</button>
            <button className={`text-toggle${muted[stem] ? ' is-active' : ''}`} type="button" aria-pressed={Boolean(muted[stem])} onClick={() => {
              const nextMuted = !muted[stem];
              setMuted((current) => ({ ...current, [stem]: nextMuted }));
              if (playing === stem && audioRef.current) audioRef.current.muted = nextMuted;
            }}>MUTE</button>
          </div>
        ))}
      </div>
      <div className="export-row">
        <p>Selected tracks retain their original timing.</p>
        <label className="format-select"><span>FORMAT</span><select value={format} onChange={(event) => setFormat(event.target.value)}><option value="wav">WAV</option><option value="mp3">MP3</option><option value="flac">FLAC</option></select></label>
        <button className="export-button" type="button" disabled={exporting} onClick={() => void exportMix()}>{exporting ? <LoaderCircle className="spin" size={15} /> : <Download size={15} />}{exporting ? 'Rendering…' : 'Export mix'}</button>
      </div>
      {error && <div className="feedback error" role="alert"><X size={16} />{error}</div>}
    </section>
  );
}
