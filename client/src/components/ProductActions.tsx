import { useEffect, useId, useRef, useState } from 'react';
import { Check, Maximize2, MoreHorizontal, Palette, UsersRound } from 'lucide-react';
import { PRODUCT_THEMES, useProductThemeStore } from '../stores/productThemeStore';

interface Props {
  onImmersive?: () => void;
  onInvite: () => void;
}

export default function ProductActions({ onImmersive, onInvite }: Props) {
  const theme = useProductThemeStore((state) => state.theme);
  const selectTheme = useProductThemeStore((state) => state.selectTheme);
  const [open, setOpen] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [themesOpen, setThemesOpen] = useState(false);
  const wrapperRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const themesId = useId();

  const close = () => {
    setOpen(false);
    setPinned(false);
    setThemesOpen(false);
  };

  useEffect(() => {
    if (!open) return;
    const onOutside = (event: PointerEvent) => {
      if (event.target instanceof Node && !wrapperRef.current?.contains(event.target)) close();
    };
    document.addEventListener('pointerdown', onOutside);
    return () => document.removeEventListener('pointerdown', onOutside);
  }, [open]);

  return (
    <div
      className="om-product-actions"
      ref={wrapperRef}
      onPointerEnter={(event) => {
        if (event.pointerType === 'mouse') setOpen(true);
      }}
      onPointerLeave={(event) => {
        if (event.pointerType === 'mouse' && !pinned && !wrapperRef.current?.contains(document.activeElement)) close();
      }}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) close();
      }}
      onKeyDown={(event) => {
        if (event.key !== 'Escape' || !open) return;
        event.stopPropagation();
        close();
        triggerRef.current?.focus();
      }}
    >
      <button
        ref={triggerRef}
        type="button"
        className="om-product-more"
        aria-controls={panelId}
        aria-expanded={open}
        onClick={() => {
          if (pinned) close();
          else {
            setOpen(true);
            setPinned(true);
          }
        }}
      >
        <MoreHorizontal size={18} aria-hidden="true" />
        <span>更多</span>
      </button>
      <div id={panelId} hidden={!open} className="om-product-actions-anchor">
        <div className="om-product-actions-panel">
          <button type="button" aria-expanded={themesOpen} aria-controls={themesId} onClick={() => setThemesOpen(!themesOpen)}>
            <Palette size={16} aria-hidden="true" />
            <span>主题</span>
            <small>{PRODUCT_THEMES.find((option) => option.id === theme)?.label}</small>
          </button>
          <div id={themesId} hidden={!themesOpen} className="om-product-themes">
            {PRODUCT_THEMES.map((option) => (
              <button
                type="button"
                key={option.id}
                aria-pressed={theme === option.id}
                onClick={() => selectTheme(option.id)}
              >
                <span className="om-product-theme-swatch" style={{ background: option.accent, borderColor: option.canvas }} />
                <span>{option.label}</span>
                {theme === option.id && <Check size={15} aria-hidden="true" />}
              </button>
            ))}
          </div>
          <button
            type="button"
            disabled={!onImmersive}
            onClick={() => { close(); onImmersive?.(); }}
          >
            <Maximize2 size={16} aria-hidden="true" />
            <span>沉浸播放</span>
            {!onImmersive && <small>进入播放后可用</small>}
          </button>
          <button type="button" onClick={() => { close(); onInvite(); }}>
            <UsersRound size={16} aria-hidden="true" />
            <span>一起听</span>
          </button>
        </div>
      </div>
    </div>
  );
}
