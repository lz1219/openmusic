import { Disc3 } from 'lucide-react';
import { getTrackKey } from '../../api/music';
import { useTrackLyrics } from '../../hooks/useTrackLyrics';
import { useSmoothPlaybackTime } from '../../hooks/useSmoothPlaybackTime';
import { filterDisplayLyrics, LYRIC_SYNC_LEAD_SEC } from '../../lib/lyricLookup';
import { findActiveLyricIndex } from '../../lib/lyricActiveIndex';
import type { ImmersiveScene } from '../../lib/immersiveScene';
import type { QueueItem } from '../../types';
import SongCover from '../SongCover';

function SceneLyrics({ song }: { song: QueueItem }) {
  const lyrics = filterDisplayLyrics(useTrackLyrics(song));
  const time = useSmoothPlaybackTime();
  const index = findActiveLyricIndex(lyrics, time + LYRIC_SYNC_LEAD_SEC);
  const current = lyrics[index];
  const upcoming = lyrics[index + 1];

  if (!lyrics.length) return <p className="om-scene-lyric-sub">暂无歌词</p>;

  return (
    <div className="om-scene-lyrics" aria-label="歌词">
      {current && (
        <div key={current.time} className="om-scene-lyric-current">
          <p>{current.text}</p>
          {current.translation && <p className="om-scene-lyric-sub">{current.translation}</p>}
        </div>
      )}
      {upcoming && <p className="om-scene-lyric-next">{upcoming.text}</p>}
    </div>
  );
}

export default function ListeningScene({ scene, song }: {
  scene: Exclude<ImmersiveScene, 'original'>;
  song: QueueItem | null | undefined;
}) {
  return (
    <section className="om-listening-scene" data-immersive-scene={scene} aria-label="沉浸播放">
      <div className="om-scene-art">
        {song ? <SongCover song={song} size="full" className="om-scene-cover" /> : <Disc3 size={76} aria-hidden="true" />}
      </div>
      <div className="om-scene-content">
        <h1>{song?.name || '等待播放'}</h1>
        {song?.artist && <p className="om-scene-artist">{song.artist}</p>}
        {song && <SceneLyrics key={getTrackKey(song)} song={song} />}
      </div>
    </section>
  );
}
