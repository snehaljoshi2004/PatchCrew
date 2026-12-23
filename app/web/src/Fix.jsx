import { useState } from 'react'

export default function Fix({ fix, online, project, onProblems, onPullRequest, onPopup }) {
  const [after, setAfter] = useState(true)
  const [copied, setCopied] = useState('')

  if (!fix?.fixed) {
    return (
      <div className="empty">
        <h1>No patch yet</h1>
        <p className="lead">Choose one or more problems first. PatchCrew then makes a patch and checks it.</p>
        <button className="main" onClick={onProblems}>Choose a problem</button>
      </div>
    )
  }

  const copy = async (file) => {
    try {
      await navigator.clipboard.writeText(file.content)
      setCopied(file.path)
      setTimeout(() => setCopied(''), 2000)
    } catch {
      onPopup({ kind: 'refused', title: 'Copying did not work', message: 'Your browser did not allow it. Download the files instead.' })
    }
  }
  const askPullRequest = () => onPopup(fix.canPullRequest ? {
    kind: 'pull-request', title: 'Open a pull request?', confirmText: 'Open pull request', confirm: onPullRequest,
    message: `The patch goes on a new branch in ${project.name}. Your main code stays the same until you merge it on GitHub.`,
  } : {
    kind: 'pull-request', title: 'PatchCrew may not write here',
    message: `This is only possible for your own projects, and only if your GitHub token has "Contents" and "Pull requests" set to "Read and write" for ${project.name}. You can still copy or download the files.`,
  })
  const one = fix.files.length === 1

  return (
    <>
      <div>
        <h1>{fix.solved.length > 1 ? `Your ${fix.solved.length} patches are ready` : 'Your patch is ready'}</h1>
        <p className="lead">{fix.pullRequest ? 'The pull request is open. Your main code changes only when you merge it.' : 'Nothing in your project has changed yet. You decide what happens next.'}</p>
      </div>
      <div className="between">
        <ul className="solved">{fix.solved.map((title, i) => <li key={i}>{title}</li>)}</ul>
        <div className="switch"><button aria-pressed={!after} onClick={() => setAfter(false)}>Old code</button><button aria-pressed={after} onClick={() => setAfter(true)}>New code</button></div>
      </div>
      {fix.files.map((file) => (
        <section key={file.path} className="file">
          <div className="between"><code>{file.path}{file.isNew && ' (new file)'}</code><button onClick={() => copy(file)}>{copied === file.path ? 'Copied' : 'Copy this file'}</button></div>
          <Code file={file} after={after} />
        </section>
      ))}
      {fix.overlaps.length > 0 && (
        <p className="note"><strong>Use only one of your patches.</strong> An earlier patch also changes {fix.overlaps.join(', ')}. Every patch starts from the original project, so the second one would undo the first. To get both, choose both problems and patch them together.</p>
      )}
      {fix.failed.length > 0 && (
        <section className="note"><strong>Not patched</strong>{fix.failed.map((f, i) => <p key={i}>{f.title}: {f.reason}</p>)}</section>
      )}
      <div className="checks">
        <section className="good"><h2>Checked</h2><ul>{fix.proof.map((t) => <li key={t}>{t}</li>)}</ul></section>
        {fix.unproven.length > 0 && <section className="open"><h2>Not checked</h2><ul>{fix.unproven.map((t) => <li key={t}>{t}</li>)}</ul></section>}
      </div>
      <div className="choices">
        {one && <button className="main" onClick={() => copy(fix.files[0])}><strong>{copied ? 'Copied' : 'Copy fixed code'}</strong>Paste it into your own file</button>}
        <a className={one ? 'button' : 'button main'} href="/api/download" download><strong>Download files</strong>Get every fixed file</a>
        {fix.pullRequest
          ? <a className="button" href={fix.pullRequest} target="_blank" rel="noreferrer"><strong>See the pull request</strong>Review and merge it on GitHub</a>
          : !online && <button onClick={askPullRequest}><strong>Open pull request</strong>Review and merge it on GitHub</button>}
      </div>
    </>
  )
}

/** One version of the changed lines, with the changed part marked */
function Code({ file, after }) {
  if (file.isNew && !after) return <p className="muted">This file did not exist.</p>
  const kind = after ? 'new' : 'old'
  const other = after ? 'old' : 'new'
  const rows = []
  file.rows.forEach((row, i) => {
    if (row.kind === 'gap') {
      if (i) rows.push(<div key={i} className="gap" />)
    } else if (row.kind !== other) {
      const partner = row.kind === kind && partnerOf(file.rows, i, other)
      rows.push(
        <div key={i} className={`line ${row.kind === kind && !file.isNew ? kind : ''}`}>
          <span className="number">{after ? row.new : row.old}</span>
          <span>{partner ? <Marked text={row.text} other={partner.text} kind={kind} /> : row.text || ' '}</span>
        </div>,
      )
    }
  })
  return <div className="code" tabIndex={0}>{rows}</div>
}

/** The line that this one replaces, when equally many lines were removed and added */
function partnerOf(rows, index, other) {
  let from = index
  let to = index
  const changed = (i) => rows[i] && (rows[i].kind === 'old' || rows[i].kind === 'new')
  while (changed(from - 1)) from--
  while (changed(to + 1)) to++
  const block = rows.slice(from, to + 1)
  const mine = block.filter((r) => r.kind !== other)
  const theirs = block.filter((r) => r.kind === other)
  return mine.length === theirs.length ? theirs[mine.indexOf(rows[index])] : null
}

function Marked({ text, other, kind }) {
  let start = 0
  while (start < Math.min(text.length, other.length) && text[start] === other[start]) start++
  let end = 0
  while (end < Math.min(text.length, other.length) - start && text.at(-1 - end) === other.at(-1 - end)) end++
  // Mark whole words, not half of one
  while (start > 0 && /\w/.test(text[start - 1])) start--
  let stop = text.length - end
  while (stop < text.length && /\w/.test(text[stop])) stop++
  if (stop <= start) return text
  return <>{text.slice(0, start)}<mark className={kind}>{text.slice(start, stop)}</mark>{text.slice(stop)}</>
}
