import { create } from 'zustand';

export const PRODUCT_THEMES = [
  { id: 'classic', label: '经典红白', accent: '#c52d45', canvas: '#f7f4f0' },
  { id: 'midnight', label: '午夜蓝', accent: '#91adff', canvas: '#161e33' },
  { id: 'mint', label: '薄荷浅色', accent: '#18795f', canvas: '#edf5ef' },
] as const;

export type ProductTheme = typeof PRODUCT_THEMES[number]['id'];

const STORAGE_KEY = 'openmusic:product-theme';

function readTheme(): ProductTheme {
  try {
    const stored = localStorage.getItem(STORAGE_KEY);
    return PRODUCT_THEMES.find((theme) => theme.id === stored)?.id ?? 'classic';
  } catch {
    return 'classic';
  }
}

export const useProductThemeStore = create<{
  theme: ProductTheme;
  selectTheme: (theme: ProductTheme) => void;
}>((set) => ({
  theme: readTheme(),
  selectTheme: (theme) => {
    set({ theme });
    try {
      localStorage.setItem(STORAGE_KEY, theme);
    } catch {
      // 本地存储受限时，当前页面仍可切换主题。
    }
  },
}));
