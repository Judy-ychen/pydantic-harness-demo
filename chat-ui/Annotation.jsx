import React, {useEffect, useLayoutEffect, useReducer, useRef, useState} from 'react';
import {annotationWarning, emptyDraft, updateReferences} from './pageReferences.mjs';

export function usePageAnnotations() {
  const [state, dispatch] = useReducer(updateReferences, emptyDraft);
  const [invalid, setInvalid] = useState([]);
  // An in-flight send must see validation replies received during preflight.
  const latest = useRef({items:state.items, invalid});
  function updateStatus(items) {
    latest.current.invalid = items;
    setInvalid(items);
  }
  useEffect(() => {
    window.setPageAnnotation = target => dispatch(target ? {type:'toggle', target} : {type:'reset'});
    window.setPageAnnotationStatus = updateStatus;
    function cancel(e){ if(e.key==='Escape')window.parent.spikeCancelPicking?.(); }
    window.addEventListener('keydown',cancel);
    return () => {
      delete window.setPageAnnotation;
      delete window.setPageAnnotationStatus;
      window.removeEventListener('keydown',cancel);
    };
  }, []);
  useLayoutEffect(() => {
    latest.current.items = state.items;
    if (!state.items.length && latest.current.invalid?.length) updateStatus([]);
    window.parent.spikeSetAnnotations?.(state.items);
  }, [state.items]);
  return {
    annotations: state.items,
    annotationWarning: annotationWarning(state.items, invalid),
    checkAnnotations: sent => annotationWarning(sent, latest.current.invalid, latest.current.items),
    removeAnnotation: item => dispatch({type:'remove', item}),
    acceptAnnotations: sent => dispatch({type:'accepted', sent}),
  };
}

export function Annotations({items, onRemove}) {
  const list = useRef(null);
  const last = items.at(-1)?.number;
  const previous = useRef(0);
  useEffect(() => {
    if (onRemove && last > previous.current && list.current) list.current.scrollTop = list.current.scrollHeight;
    previous.current = last || 0;
  }, [last, onRemove]);
  if (!items.length) return null;
  return <div ref={list} className="page-refs" role="list" aria-label={'页面批注，共 '+items.length+' 项'}>
    {items.map(target => <Annotation key={target.number} target={target} onRemove={onRemove}/>)}
  </div>;
}

const names = { button:'按钮', a:'链接', img:'图片', svg:'插图', p:'段落', li:'列表项' };
function Annotation({target, onRemove}) {
  const type = /^h[1-6]$/.test(target.tag) ? '标题' : Object.hasOwn(names,target.tag) ? names[target.tag] : '元素';
  return <div className="page-ref" role="listitem">
    <div className="ref-mark">#{target.number}</div>
    <details>
      <summary title="查看元素位置">
        <span className="ref-meta">{type} · {target.tag.toUpperCase()} <span aria-hidden="true">⌄</span></span>
        <strong dir="auto">{target.text || target.selector}</strong>
      </summary>
      <code>{target.path}　{target.selector}</code>
    </details>
    {onRemove && <button type="button" onClick={()=>onRemove(target)} aria-label={'移除批注 #'+target.number+' '+(target.text || type)} title="移除这条批注">
      <svg width="16" height="16" viewBox="0 0 16 16" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden="true"><path d="M4 4l8 8m0-8-8 8"/></svg>
    </button>}
  </div>;
}
