import React, { useEffect, useState } from 'react'
import { ChevronRight } from 'lucide-react'
import { api, dateTime } from '../../../services/api'
import { Modal } from '../../../components/WorkbenchUi'
import { FormulaIntake } from './FormulaIntake'
import './RecentFormulas.css'

/** @typedef {{id:string,name:string,created:number,text:string,preview:{diagram:string}}} Entry */
/** @typedef {{path:string,version:number,refresh:()=>void}} Library */
/** @param {{library:Library,drawing:object,locked:boolean}} props */
export default function RecentFormulas({ library, drawing, locked }) {
  const { path, version } = library
  const [page, setPage] = useState(0)
  const [expanded, setExpanded] = useState(false)
  const [retry, setRetry] = useState(0)
  const [records, setRecords] = useState(/** @type {Entry[]} */ ([]))
  const [more, setMore] = useState(false)
  const [failed, setFailed] = useState(false)
  const [selected, setSelected] = useState(/** @type {{id:string}|null} */ (null))
  const [open, setOpen] = useState(false)
  const [loaded, setLoaded] = useState(/** @type {Entry|null} */ (null))
  const [problem, setProblem] = useState(false)
  useEffect(() => {
    setPage(0)
    setExpanded(false)
  }, [version])
  useEffect(() => {
    const ctl = new AbortController()
    setFailed(false)
    api(path + '?offset=' + page * 5, { signal: ctl.signal, cache: 'no-store' })
      .then((data) => {
        if (ctl.signal.aborted) return
        setRecords(data.items)
        setMore(data.more)
      })
      .catch(() => {
        if (!ctl.signal.aborted) {
          setFailed(true)
          setRecords([])
        }
      })
    return () => ctl.abort()
  }, [path, version, retry, page])
  useEffect(() => {
    if (!selected) return
    const ctl = new AbortController()
    api(path + '?item=' + encodeURIComponent(selected.id), { signal: ctl.signal, cache: 'no-store' })
      .then((data) => {
        if (ctl.signal.aborted) return
        const record = data.items[0]
        if (record?.id !== selected.id) throw Error()
        setLoaded(record)
      })
      .catch(() => {
        if (!ctl.signal.aborted) setProblem(true)
      })
    return () => ctl.abort()
  }, [path, selected])
  function cancel() {
    setOpen(false)
    setSelected(null)
    setRetry((n) => n + 1)
  }
  return (
    <>
      {failed ? (
        <small className="v2-warn">
          最近导入读取失败。
          <button type="button" className="text-button" onClick={() => setRetry((n) => n + 1)}>
            重新读取
          </button>
        </small>
      ) : (
        records.length > 0 && (
          <section aria-label="最近导入" className="recent-formulas">
            <header>
              <strong>最近导入</strong>
              <small>仅自己可见</small>
              {(records.length > 1 || page > 0) && (
                <button
                  type="button"
                  className="text-button"
                  aria-expanded={expanded}
                  onClick={() => {
                    setExpanded(!expanded)
                    setPage(0)
                  }}
                >
                  {expanded ? '收起' : '查看全部'}
                </button>
              )}
            </header>
            {(expanded ? records : records.slice(0, 1)).map((row) => (
              <button
                type="button"
                key={row.id}
                className="recent-formula"
                disabled={locked}
                title={row.name + ' · 载入并核对'}
                onClick={() => {
                  setProblem(false)
                  setLoaded(null)
                  setSelected({ id: row.id })
                  setOpen(true)
                }}
              >
                <img alt="" src={'data:image/svg+xml;base64,' + row.preview.diagram} />
                <span>
                  <b dir="auto">{row.name}</b>
                  <small>{dateTime(row.created)}</small>
                </span>
                <ChevronRight size={15} aria-hidden="true" />
              </button>
            ))}
            {expanded && (more || page > 0) && (
              <footer>
                <button
                  type="button"
                  className="text-button"
                  disabled={!page}
                  onClick={() => setPage(page - 1)}
                >
                  上一页
                </button>
                <small>第 {page + 1} 页</small>
                <button
                  type="button"
                  className="text-button"
                  disabled={!more}
                  onClick={() => setPage(page + 1)}
                >
                  下一页
                </button>
              </footer>
            )}
          </section>
        )
      )}
      {selected && open && !loaded && (
        <Modal wide={false} pending={false} title="读取最近导入" onClose={cancel}>
          {problem ? (
            <p role="alert">未能载入，请关闭后重新选择。</p>
          ) : (
            <p role="status">正在核对并读取通式…</p>
          )}
        </Modal>
      )}
      {loaded && <FormulaIntake initial={loaded} {...{ library, drawing, locked, open, setOpen }} />}
    </>
  )
}
