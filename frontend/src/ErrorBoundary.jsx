import React from 'react'

export default class ErrorBoundary extends React.Component {
  state = { failed: false, attempt: 0 }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  retry = () => {
    this.setState(
      /** @param {{attempt: number}} state */ (state) => ({
        failed: false,
        attempt: state.attempt + 1,
      }),
    )
  }

  render() {
    if (this.state.failed) {
      return (
        <main className="loading">
          <section role="alert">
            <h1>工作台显示失败</h1>
            <p>页面暂时无法显示。重试会重新打开工作台，未保存的修改可能丢失。</p>
            <button type="button" className="button primary" onClick={this.retry}>
              重试打开工作台
            </button>
          </section>
        </main>
      )
    }
    return <React.Fragment key={this.state.attempt}>{this.props.children}</React.Fragment>
  }
}
