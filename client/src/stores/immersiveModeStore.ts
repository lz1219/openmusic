import { create } from 'zustand';
import { readRoomImmersiveMode, writeRoomImmersiveMode } from '../lib/roomImmersiveMode';
import { readImmersiveScene } from '../lib/immersiveScene';

interface ImmersiveModeStore {
  enabled: boolean;
  /** 进入过渡期间也生效，使预加载/换源按沉浸音质上限拉取 */
  qualityCapActive: boolean;
  setEnabled: (enabled: boolean, qualityCap?: boolean) => void;
  setQualityCapActive: (active: boolean) => void;
  toggle: () => void;
}

export const useImmersiveModeStore = create<ImmersiveModeStore>((set, get) => ({
  enabled: readRoomImmersiveMode(),
  qualityCapActive: readRoomImmersiveMode() && readImmersiveScene() === 'original',
  setEnabled: (enabled, qualityCap = enabled && readImmersiveScene() === 'original') => {
    writeRoomImmersiveMode(enabled);
    set({ enabled, qualityCapActive: enabled && qualityCap });
  },
  setQualityCapActive: (active) => {
    set({ qualityCapActive: active });
  },
  toggle: () => {
    const next = !get().enabled;
    get().setEnabled(next);
  },
}));
