import { Fragment, useEffect, useMemo, useRef, useState } from 'react'

const COLORS = ['#9A89EA', '#55AEE0', '#E387B0', '#3DBB8E', '#E0A021', '#7C8DB5']
const KIDS = 5    // connected files shown behind each file at first
const LOOSE = 8

export default function Structure({ project }) {
  const files = useMemo(() => new Map(project.files.map((f) => [f.path, f])), [project])
  const colors = useMemo(() => colorFolders(project.files), [project])
  const [root, setRoot] = useState(project.start)
  const [picked, setPicked] = useState(project.start || project.files[0]?.path)
  const [allLoose, setAllLoose] = useState(false)
  const file = files.get(picked)
  const loose = useMemo(() => looseFiles(project, files), [project, files])
  const color = (path) => colors.get(folderOf(path)) || '#A9A4C4'
  const shared = { picked, onPick: setPicked, color }
  const { install, settings, run } = project.howToRun

  return (
    <>
      <div>
        <h1>How {project.name.split('/')[1]} works</h1>
        {project.overview && <p className="lead">{project.overview}</p>}
      </div>
      <div className="layout">
        <section className="panel tree">
          <h2>All files</h2>
          <Tree files={project.files} start={project.canStart ? project.start : null} {...shared} />
          {project.hiddenFiles > 0 && <p className="muted">{project.hiddenFiles} more files are not shown.</p>}
        </section>
        <div className="side">
          <section className="panel">
            <div className="between">
              <h2>{root !== project.start ? `What ${nameOf(root)} uses` : project.canStart ? 'What happens when you start it' : 'How the main code is connected'}</h2>
              {root !== project.start && <button onClick={() => { setRoot(project.start); setPicked(project.start) }}>Back to {nameOf(project.start)}</button>}
            </div>
            {root ? <div className="picture" tabIndex={0}><Branch key={root} node={picture(files, root)} isStart={root === project.start && project.canStart} {...shared} /></div>
              : <p className="muted">No connected Python files were found.</p>}
            {loose.length > 0 && (
              <div className="loose">
                <p><strong>Not connected yet.</strong> No other file imports {loose.length > 1 ? 'these files' : 'this file'}.{loose.some((f) => f.command) && (loose.length > 1 ? ' Some can be started by themselves.' : ' It can be started by itself.')}</p>
                <div>{loose.slice(0, allLoose ? undefined : LOOSE).map((f) => <Node key={f.path} path={f.path} file={f} {...shared} />)}</div>
                {!allLoose && loose.length > LOOSE && <button onClick={() => setAllLoose(true)}>Show {loose.length - LOOSE} more</button>}
              </div>
            )}
          </section>
          {file && <Details file={file} files={files} onPick={setPicked} canShow={file.uses?.length > 0 && picked !== root} onShow={() => setRoot(picked)} />}
          {(install.length > 0 || run) && (
            <section className="panel run">
              <h2>How to run it</h2>
              <ol>
                {install.map((command) => <li key={command}>Install what it needs<code>{command}</code></li>)}
                {settings.length > 0 && <li>Fill in these settings, if you need them<code>{settings.join(', ')}</code></li>}
                {run && <li>Start it<code>{run}</code></li>}
              </ol>
            </section>
          )}
        </div>
      </div>
    </>
  )
}

const folderOf = (path) => path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : ''
const nameOf = (path) => {
  const parts = path.split('/')
  return parts.at(-1) === '__init__.py' ? parts.slice(-2).join('/') : parts.at(-1)
}

/** Long names may continue on the next line after a _ or -, not in the middle of a word */
const breakable = (name) => name.split(/(?<=[_-])/).map((part, i) => <Fragment key={i}>{i > 0 && <wbr />}{part}</Fragment>)

function colorFolders(files) {
  const folders = [...new Set(files.filter((f) => f.python && !f.empty && !f.test).map((f) => folderOf(f.path)).filter(Boolean))]
  return new Map(folders.map((f, i) => [f, COLORS[i % COLORS.length]]))
}

/** Two steps of connections behind a file. Every file appears once, as close to the start as possible. */
function picture(files, root) {
  const top = { path: root, file: files.get(root), kids: [], behind: 0 }
  const seen = new Set([root])
  let level = [top]
  for (let depth = 0; depth < 2; depth++) {
    const next = []
    for (const node of level) {
      for (const link of node.file?.uses || []) {
        const target = files.get(link.path)
        const id = link.path || link.missing
        if (seen.has(id) || target?.empty) continue
        seen.add(id)
        const kid = { path: link.path, file: target, missing: link.missing, when: link.when, kids: [], behind: 0 }
        node.kids.push(kid)
        next.push(kid)
      }
    }
    level = next
  }
  for (const node of level) node.behind = (node.file?.uses || []).filter((l) => !seen.has(l.path || l.missing) && !files.get(l.path)?.empty).length
  return top
}

/** Python files that nothing imports and that the picture does not reach */
function looseFiles(project, files) {
  const reached = new Set()
  const queue = [project.start]
  while (queue.length) {
    const path = queue.pop()
    if (!path || reached.has(path)) continue
    reached.add(path)
    for (const link of files.get(path)?.uses || []) queue.push(link.path)
  }
  return project.files.filter((f) => f.python && !f.test && !f.empty && !reached.has(f.path) && !f.usedBy.some((u) => !files.get(u)?.test))
}

function Branch({ node, isStart, ...shared }) {
  const [all, setAll] = useState(false)
  const kids = all ? node.kids : node.kids.slice(0, KIDS)
  const hidden = node.kids.length - kids.length
  return (
    <div className="branch">
      <div className="spot">
        {node.when && <span className="when">{node.when}</span>}
        <Node path={node.path} file={node.file} missing={node.missing} behind={node.behind} isStart={isStart} {...shared} />
      </div>
      {kids.length > 0 && (
        <div className="kids">
          {kids.map((kid) => (
            <div key={kid.path || kid.missing} className={`kid ${kid.missing ? 'cut' : ''} ${kid.when ? 'labelled' : ''}`}><Branch node={kid} {...shared} /></div>
          ))}
          {hidden > 0 && <div className="kid"><button onClick={() => setAll(true)}>{hidden} more</button></div>}
        </div>
      )}
    </div>
  )
}

function Node({ path, file, missing, behind, isStart, picked, onPick, color }) {
  if (!path) return <div className="node gone"><code>{missing}</code><span>Does not exist</span></div>
  return (
    <button className={`node ${isStart ? 'start' : ''} ${file.broken ? 'broken' : ''}`} style={{ '--folder': color(path) }} aria-pressed={picked === path} title={path} onClick={() => onPick(path)}>
      {isStart && <strong>Start here</strong>}
      <code>{breakable(nameOf(path))}</code>
      {file.label && <span>{file.label}</span>}
      {behind > 0 && <small>uses {behind} more</small>}
    </button>
  )
}

function Details({ file, files, onPick, canShow, onShow }) {
  const box = useRef(null)
  const first = useRef(true)
  // In a large project the explanation can be out of sight, so bring it into view after a click
  useEffect(() => {
    if (first.current) first.current = false
    else box.current.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  }, [file])
  const usedBy = file.usedBy || []
  const uses = (file.uses || []).filter((l) => l.path && !files.get(l.path)?.empty)
  const links = (paths) => paths.slice(0, 12).map((p) => <button key={p} className="link" title={p} onClick={() => onPick(p)}>{nameOf(p)}</button>)
  return (
    <section ref={box} className="details" aria-live="polite">
      <div className="what">
        <h2><code>{file.path}</code></h2>
        <p>{file.note}</p>
        {canShow && <button onClick={onShow}>Show what this file uses</button>}
      </div>
      {file.python && (
        <dl>
          <dt>Used by</dt><dd>{usedBy.length ? links(usedBy) : file.command ? 'You start this file yourself' : 'No other file'}{usedBy.length > 12 && ` and ${usedBy.length - 12} more`}</dd>
          {uses.length > 0 && <><dt>Uses</dt><dd>{links(uses.map((l) => l.path))}{uses.length > 12 && ` and ${uses.length - 12} more`}</dd></>}
          {file.command && <><dt>Run it</dt><dd><code className="command">{file.command}</code></dd></>}
        </dl>
      )}
    </section>
  )
}

function Tree({ files, start, ...shared }) {
  const shown = files.filter((f) => !f.empty)
  const top = useMemo(() => {
    const root = { folders: new Map(), files: [] }
    for (const file of shown) {
      let at = root
      for (const name of file.path.split('/').slice(0, -1)) {
        if (!at.folders.has(name)) at.folders.set(name, { folders: new Map(), files: [] })
        at = at.folders.get(name)
      }
      at.files.push(file)
    }
    return root
  }, [files])
  const empty = files.length - shown.length
  return (
    <>
      <Folder node={top} path="" open={shown.length <= 60} start={start} {...shared} />
      {empty > 0 && <p className="muted">{empty === 1 ? '1 empty file is' : `${empty} empty files are`} hidden.</p>}
    </>
  )
}

function Folder({ node, path, open, start, picked, onPick, color }) {
  const shared = { open, start, picked, onPick, color }
  return (
    <ul>
      {node.files.filter((f) => f.path === start).concat(node.files.filter((f) => f.path !== start)).map((f) => (
        <li key={f.path}>
          <button className="row" aria-pressed={picked === f.path} onClick={() => onPick(f.path)}>
            <span>{breakable(f.path.split('/').at(-1))}</span>
            {f.path === start && <em className="start">Start</em>}{f.broken && <em className="broken">Broken</em>}
          </button>
        </li>
      ))}
      {[...node.folders].map(([name, inside]) => {
        const here = path ? `${path}/${name}` : name
        return (
          <li key={name}>
            <Closable open={open || (start || '').startsWith(`${here}/`)} title={<><svg aria-hidden="true" width="18" height="15" viewBox="0 0 18 15"><path d="M0 3a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H2a2 2 0 0 1-2-2z" fill={color(`${here}/x`)} /></svg>{name}/</>}>
              <Folder node={inside} path={here} {...shared} />
            </Closable>
          </li>
        )
      })}
    </ul>
  )
}

/** A folder that draws its contents only when it is open, so that large projects stay fast */
function Closable({ open: first, title, children }) {
  const [open, setOpen] = useState(first)
  return <><button className="row folder" aria-expanded={open} onClick={() => setOpen(!open)}>{title}</button>{open && children}</>
}
