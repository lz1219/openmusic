import { useEffect, useState } from 'react';
import { Disc3 } from 'lucide-react';
import { fetchDjHotRadios, fetchDjPrograms } from '../api/music/djRadio';
import { importPlaylist } from '../api/music/playlist';
import { getPlatformHotSongs, getNeteaseHotToplist } from '../api/music/toplist';
import { getRecommendedPlaylists } from '../lib/recommendedPlaylists';
import type { Song } from '../types';
import { ListeningTrackRows } from './ListeningWorkspace';

const sections = [
  { id: 'recommend', label: '推荐歌单' },
  { id: 'charts', label: '热歌榜' },
  { id: 'radio', label: '音乐电台' },
] as const;

type Section = typeof sections[number]['id'];
type Collection = { id: string; name: string; cover?: string; subtitle?: string; load: () => Promise<Song[]> };

export default function ListeningDiscovery({ onPlay, compact = false }: { onPlay: (song: Song, context?: Song[]) => void; compact?: boolean }) {
  const [section, setSection] = useState<Section>('recommend');
  const [collections, setCollections] = useState<Collection[]>([]);
  const [songs, setSongs] = useState<Song[]>([]);
  const [collection, setCollection] = useState<Collection | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError('');
    setCollections([]);
    setSongs([]);

    const load = async () => {
      if (collection) {
        const result = await collection.load();
        if (!cancelled) setSongs(result);
      } else if (section === 'charts') {
        const popular = await getPlatformHotSongs(24).catch(() => []);
        const result = popular.length ? popular : (await getNeteaseHotToplist(24)).songs;
        if (!cancelled) setSongs(result);
      } else if (section === 'radio') {
        const radios = await fetchDjHotRadios();
        if (!cancelled) setCollections(radios.slice(0, 18).map((radio) => ({
          id: radio.id, name: radio.name, cover: radio.coverImgUrl, subtitle: radio.creatorName,
          load: async () => (await fetchDjPrograms(radio.id, 1, 40, undefined, { knownName: radio.name, knownTotal: radio.trackCount })).songs,
        })));
      } else {
        const data = await getRecommendedPlaylists();
        if (!cancelled) setCollections([...data.neteasePlaylists, ...data.qqPlaylists].slice(0, 24).map((playlist) => ({
          id: `${playlist.platform}:${playlist.id}`, name: playlist.name, cover: playlist.coverImgUrl, subtitle: playlist.creatorName,
          load: async () => (await importPlaylist(playlist.platform, playlist.id)).songs,
        })));
      }
    };

    void load().catch((reason) => {
      if (!cancelled) setError(reason instanceof Error ? reason.message : '加载失败，请重试');
    }).finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [section, collection, attempt]);

  return (
    <>
      {!compact && <div className="om-workspace-heading"><h1>发现</h1></div>}
      {!compact && <div className="om-workspace-filters" aria-label="发现分类">
        {sections.map(({ id, label }) => (
          <button type="button" key={id} aria-pressed={section === id} onClick={() => { setSection(id); setCollection(null); }}>{label}</button>
        ))}
      </div>}
      <section className={compact ? 'om-home-discovery-shelf' : 'om-workspace-panel'}>
        <div className="om-workspace-panel-heading"><h2>{collection?.name ?? sections.find(({ id }) => id === section)?.label}</h2>
          {collection && <button type="button" onClick={() => setCollection(null)}>返回列表</button>}
        </div>
        {loading ? <p role="status" className="om-workspace-placeholder">正在加载…</p> : error ? (
          <div className="om-workspace-placeholder"><p role="alert">{error}</p><button className="om-workspace-primary mt-3" type="button" onClick={() => setAttempt(attempt + 1)}>重试</button></div>
        ) : section === 'charts' || collection ? (
          <ListeningTrackRows songs={songs} empty="暂无歌曲" onPlay={(song) => onPlay(song, songs.slice(songs.indexOf(song) + 1))} />
        ) : collections.length ? (
          <div className="om-workspace-collections">
            {collections.slice(0, compact ? 6 : collections.length).map((item) => (
              <button key={item.id} type="button" onClick={() => setCollection(item)}>
                <div>{item.cover ? <img src={item.cover} loading="lazy" alt="" /> : <Disc3 size={30} aria-hidden="true" />}</div>
                <strong>{item.name}</strong>
                {item.subtitle && <small>{item.subtitle}</small>}
              </button>
            ))}
          </div>
        ) : <p className="om-workspace-placeholder">当前音源暂无内容</p>}
      </section>
    </>
  );
}
