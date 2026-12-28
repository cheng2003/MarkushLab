import React from 'react'
import { Mol } from './WorkbenchUi'

export default function BatchReview({ review }) {
  if (!review || (review.complete && !review.focus)) return null
  const options = review.options || []
  const message = options.length
    ? (options[0].kind === 'series' ? '可另列通式' : '可局部调整') + '，请比较新旧范围。'
    : review.portfolio
      ? `另列 ${review.portfolio.series.length} 组可补齐 ${review.portfolio.gained.length} 条，请比较范围。`
      : review.summary
  return (
    <details className="drawing-review" aria-label="本机分组核对">
      <summary>本机分组核对 · {message}</summary>
      {review.focus && <p>{review.focus}</p>}
      {review.comparison && (
        <div>
          <p>对照{review.comparison.reference}。这里只比较已有取值，清单外组合请在保存预览中核对。</p>
          {[
            ['gained', '新增匹配'],
            ['lost', '失去匹配'],
            ['changed', '原有取值有变'],
            ['unverified', '取值尚未对照'],
          ].map(([key, label]) => {
            const ids = review.comparison[key]
            return ids.length ? (
              <details key={key}>
                <summary>
                  {label} · {ids.length} 条
                </summary>
                <p>{ids.join('、')}</p>
              </details>
            ) : null
          })}
        </div>
      )}
      {review.groups.map((group) => (
        <details key={group.kind}>
          <summary>
            {group.label} · {group.ids.length} 条
          </summary>
          <p>{group.ids.join('、')}</p>
        </details>
      ))}
      {!!review.frameworks?.length && (
        <p>
          仅按环骨架归组，仍需分别确认取值。已检查 {review.scanned} / {review.missed}{' '}
          条未匹配结构，最多列出五组。
        </p>
      )}
      {review.frameworks?.map((group) => (
        <details key={group.first}>
          <summary>
            先看 {group.first} · 同一环骨架 {group.ids.length} 条
          </summary>
          <p>{group.ids.join('、')}</p>
        </details>
      ))}
      {review.portfolio && (
        <section>
          <strong>
            保留原图，另列 {review.portfolio.series.length} 组可覆盖其余 {review.portfolio.gained.length} 条
          </strong>
          <p>
            本批编号各自只匹配一组，原图保留 {review.portfolio.retained}{' '}
            条。组合范围是否重叠仍需核对，未改稿。
          </p>
          {review.portfolio.series.map((group, index) => (
            <details key={group.core}>
              <summary>
                补充通式 {index + 1} · {group.ids.length} 条 · 先看 {group.examples.join('、')}
              </summary>
              <Mol smiles={group.core} monochrome alt={'补充通式 ' + (index + 1)} />
              <p>根据{group.basis}提出，已用整批复核。可复制通式另行预览。</p>
              <code>{group.core}</code>
              <p>{group.ids.join('、')}</p>
            </details>
          ))}
          <p>
            {review.portfolio.scope_complete
              ? '清单外组合 ' + review.portfolio.extra_count + ' 个。'
              : '组合范围尚未核完。'}
          </p>
        </section>
      )}
      {review.skipped && <p>只有整批核实且旧编号归属无冲突时才列出方案。本次保留原图，仍可按编号核对。</p>}
      {options.map((item) => (
        <section key={item.kind}>
          <strong>{item.kind === 'series' ? '保留原图，另列一组' : '局部调整副本'}</strong>
          {item.kind === 'series' && <Mol smiles={item.core} monochrome alt="另列通式的本机试算" />}
          <p>对比原图新增 {item.gained.join('、')}，未丢失原有匹配。原图取值仍需核对。</p>
          {item.remaining.length > 0 && <p>仍待核对 {item.remaining.join('、')}</p>}
          <p>
            {item.scope_complete ? '清单外组合 ' + item.extra_count + ' 个。' : '组合范围尚未核完。'}
            仅供比较，未改动原图或稿件。
          </p>
          {item.kind === 'series' && (
            <p>
              可复制此通式另行预览。<code>{item.core}</code>
            </p>
          )}
        </section>
      ))}
    </details>
  )
}
