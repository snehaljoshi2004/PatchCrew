import { useEffect, useRef } from 'react'

const ICONS = {
  docker: ['red', 'M32 20v14M52 20v14M24 34h36v8c0 10-8 17-18 17s-18-7-18-17zM42 59v11'],
  github: ['red', 'M36 48l-6 6a9 9 0 0 1-13-13l9-9a9 9 0 0 1 12 0M48 36l6-6a9 9 0 0 1 13 13l-9 9a9 9 0 0 1-12 0M38 22l-3-7M46 62l3 7'],
  'pull-request': ['purple', 'M28 18a6 6 0 1 0 .1 0M28 54a6 6 0 1 0 .1 0M56 26a6 6 0 1 0 .1 0M28 30v24M56 38c0 12-28 6-28 16'],
  careful: ['yellow', 'M42 18l26 46H16zM42 36v12M42 56v.5'],
  other: ['red', 'M42 16a26 26 0 1 0 .1 0M42 30v14M42 53v.5'],
}
const YELLOW = ['careful', 'not-a-bug', 'no-fix', 'refused']

/** Every error, warning and question is shown here */
export default function Popup({ popup, onClose, onThrowAway }) {
  const box = useRef(null)
  useEffect(() => { if (!box.current.open) box.current.showModal() }, [])
  const [color, path] = ICONS[popup.kind] || (YELLOW.includes(popup.kind) ? ICONS.careful : ICONS.other)

  let buttons = <button className="main" onClick={onClose}>Close</button>
  if (popup.kind === 'careful') buttons = <><button className="main" onClick={onClose}>Show the code</button><button onClick={onThrowAway}>Throw it away</button></>
  else if (popup.confirm) buttons = <><button className="main" onClick={popup.confirm}>{popup.confirmText}</button><button onClick={onClose}>Cancel</button></>
  else if (popup.anyway) buttons = <><button className="main" onClick={popup.anyway}>Try anyway</button><button onClick={onClose}>Cancel</button></>
  else if (popup.again) buttons = <><button className="main" onClick={popup.again}>Try again</button><button onClick={onClose}>Close</button></>

  return (
    <dialog ref={box} onClose={onClose} aria-labelledby="popup-title">
      <svg className={color} aria-hidden="true" width="68" height="68" viewBox="0 0 84 84"><rect x="2" y="2" width="80" height="80" rx="20" /><path d={path} /></svg>
      <div>
        <h2 id="popup-title">{popup.title}</h2>
        {popup.message && <p>{popup.message}</p>}
        {popup.kind === 'not-a-bug' && <p>PatchCrew is made for fixing bugs.</p>}
        {popup.list && <ul>{popup.list.map((text) => <li key={text}>{text}</li>)}</ul>}
        {popup.failed?.map((f) => <div key={f.title} className="failed"><strong>{f.title}</strong><p>{f.reason}</p></div>)}
        <div className="buttons">{buttons}</div>
      </div>
    </dialog>
  )
}
