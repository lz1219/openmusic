import { useCallback, useEffect, useRef, useState } from 'react';
import { fetchPersonalFm, getSongUrl, songKey } from '../api/music';
import { configureInlineAudio } from '../lib/audioUnlock';
import { readListeningHistory, recordListeningHistory } from '../lib/listeningHistory';
import type { PlayMode } from '../lib/playMode';
import { isQishuiLocalPlaybackUrl, resolveQishuiLocalPlaybackUrl } from '../lib/qishuiLocalPlayback';
import type { MusicSource, Song } from '../types';

export type PersonalPlayMode = Exclude<PlayMode, 'user-round-robin'>;
type Roaming = { source: MusicSource; mode: string };

export function usePersonalPlayback(accountId: string | null, favorites: Song[]) {
  const audio = useRef<HTMLAudioElement | null>(null);
  const request = useRef<AbortController | null>(null);
  const roamingRequest = useRef<AbortController | null>(null);
  const [roaming, setRoaming] = useState<Roaming | null>(null);
  const [songs, setSongs] = useState<Song[]>([]);
  const [current, setCurrent] = useState<Song | null>(null);
  const [playing, setPlaying] = useState(false);
  const [loading, setLoading] = useState(false);
  const [position, setPosition] = useState(0);
  const [duration, setDuration] = useState(0);
  const [error, setError] = useState('');
  const [mode, setMode] = useState<PersonalPlayMode>('order');
  const started = useRef(false);

  useEffect(() => {
    setSongs([]);
    setCurrent(null);
    setPlaying(false);
    setLoading(false);
    setPosition(0);
    setDuration(0);
    setError('');
    setMode('order');
    setRoaming(null);
    if (!accountId) return;

    const element = new Audio();
    configureInlineAudio(element);
    element.preload = 'metadata';
    audio.current = element;
    const updateTime = () => setPosition(element.currentTime);
    const updateDuration = () => setDuration(Number.isFinite(element.duration) ? element.duration : 0);
    const onPlaying = () => { setPlaying(true); setLoading(false); setError(''); };
    const onPause = () => setPlaying(false);
    const onError = () => { setLoading(false); setError('当前音源播放失败，可以重试或切换歌曲'); };
    element.addEventListener('timeupdate', updateTime);
    element.addEventListener('durationchange', updateDuration);
    element.addEventListener('playing', onPlaying);
    element.addEventListener('pause', onPause);
    element.addEventListener('error', onError);
    return () => {
      request.current?.abort();
      roamingRequest.current?.abort();
      roamingRequest.current = null;
      started.current = false;
      audio.current = null;
      element.removeEventListener('timeupdate', updateTime);
      element.removeEventListener('durationchange', updateDuration);
      element.removeEventListener('playing', onPlaying);
      element.removeEventListener('pause', onPause);
      element.removeEventListener('error', onError);
      element.pause();
      element.removeAttribute('src');
      element.load();
    };
  }, [accountId]);

  const play = useCallback(async (song: Song) => {
    const element = audio.current;
    if (!element || !accountId) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    element.pause();
    element.removeAttribute('src');
    element.load();
    started.current = false;
    setCurrent(song);
    setPlaying(false);
    setLoading(true);
    setPosition(0);
    setDuration(0);
    setError('');

    try {
      let url = await getSongUrl(song);
      controller.signal.throwIfAborted();
      if (isQishuiLocalPlaybackUrl(url)) {
        const local = await resolveQishuiLocalPlaybackUrl(url, controller.signal);
        if (local.status !== 'ok') throw new Error('无法加载汽水音乐音频');
        url = local.url;
      }
      controller.signal.throwIfAborted();
      element.src = url;
      await element.play();
      if (!controller.signal.aborted) {
        started.current = true;
        recordListeningHistory(accountId, song);
      }
    } catch (reason) {
      if (!controller.signal.aborted) {
        setError(reason instanceof DOMException && reason.name === 'NotAllowedError'
          ? '轻触播放按钮开始播放'
          : '当前音源播放失败，可以重试或切换歌曲');
      }
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [accountId]);

  const select = (selection: Song | Song[], context: Song[] = []) => {
    stopRoaming();
    const list = Array.isArray(selection) ? selection : [selection, ...context];
    const unique = [...new Map(list.map((song) => [songKey(song), song])).values()];
    if (!unique.length) return;
    setSongs(unique);
    void play(unique[0]);
  };

  const stopRoaming = () => {
    roamingRequest.current?.abort();
    roamingRequest.current = null;
    setRoaming(null);
  };

  const loadRoaming = useCallback(async (settings: Roaming) => {
    if (!accountId || roamingRequest.current) return;
    const controller = new AbortController();
    roamingRequest.current = controller;
    setError('');
    try {
      const exclude = readListeningHistory(accountId).filter((song) => song.source === settings.source).map((song) => song.id);
      const batch = await fetchPersonalFm(settings.source, settings.mode, exclude, current?.source === settings.source ? current.id : undefined, controller.signal);
      controller.signal.throwIfAborted();
      if (!batch.length) { setError('这个音源暂时没有返回漫游歌曲'); return; }
      setRoaming(settings);
      setMode('order');
      setSongs(batch);
      void play(batch[0]);
    } catch (reason) {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : '私人漫游加载失败');
    } finally {
      if (roamingRequest.current === controller) roamingRequest.current = null;
    }
  }, [accountId, current, play]);

  const move = useCallback((direction: 1 | -1, ended = false) => {
    if (!current) return;
    const index = songs.findIndex((song) => songKey(song) === songKey(current));
    if (direction === 1 && ended && mode === 'loop-one') {
      void play(current);
      return;
    }
    let next: Song | undefined;
    if (direction === 1 && (mode === 'shuffle' || mode === 'shuffle-loop' || mode === 'favorite-shuffle' || mode === 'artist-shuffle')) {
      const pool = mode === 'favorite-shuffle' ? favorites
        : mode === 'artist-shuffle' ? songs.filter((song) => song.artist === current.artist) : songs;
      const other = pool.filter((song) => songKey(song) !== songKey(current));
      next = other[Math.floor(Math.random() * other.length)] ?? (mode === 'shuffle-loop' ? current : undefined);
    } else {
      const adjacent = index + direction;
      next = mode === 'loop-all' ? songs[(adjacent + songs.length) % songs.length] : songs[adjacent];
    }
    if (next) void play(next);
    else {
      if (ended) setPlaying(false);
      if (direction === 1 && roaming) void loadRoaming(roaming);
    }
  }, [current, favorites, loadRoaming, mode, play, roaming, songs]);

  useEffect(() => {
    const element = audio.current;
    if (!element) return;
    const onEnded = () => move(1, true);
    element.addEventListener('ended', onEnded);
    return () => element.removeEventListener('ended', onEnded);
  }, [accountId, move]);

  const toggle = async () => {
    const element = audio.current;
    if (!element || !current || loading) return;
    if (!element.paused) { element.pause(); return; }
    if (!element.src || element.error) { void play(current); return; }
    try {
      await element.play();
      if (!started.current && audio.current === element) {
        started.current = true;
        recordListeningHistory(accountId, current);
      }
    } catch {
      if (audio.current === element) setError('播放未能继续，请重试');
    }
  };

  const seek = (time: number) => {
    const element = audio.current;
    if (element && Number.isFinite(element.duration)) element.currentTime = Math.max(0, Math.min(time, element.duration));
  };

  const snapshot = () => ({ song: current, position: audio.current?.currentTime || 0, playing: Boolean(audio.current && !audio.current.paused) });
  const currentIndex = current ? songs.findIndex((song) => songKey(song) === songKey(current)) : -1;

  return { current, playing, loading, position, duration, error, mode, setMode, songs, currentIndex, select, play, toggle, move, seek, snapshot, roaming, loadRoaming, stopRoaming };
}
