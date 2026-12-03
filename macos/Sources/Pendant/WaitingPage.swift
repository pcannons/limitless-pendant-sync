import Foundation

/// What a page shows until the journal answers. Nothing is visible for the first moment, so a quick start never flashes it.
func waitingPage(_ state: JournalServer.State) -> String {
    var stuck = false
    var words = """
    <h1>Opening your journal</h1>
    <p>This takes a little longer right after your Mac starts up.</p>
    """
    if case .stuck(let reason) = state {
        stuck = true
        let shown = reason
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
        words = """
        <h1>Your journal can’t open yet</h1>
        <p class="why">\(shown)</p>
        <p class="note">Pendant keeps trying, and opens the journal as soon as it can.</p>
        """
    }
    let bars = [10, 22, 34, 18, 44, 26, 36, 16, 8].enumerated()
        .map { "<i style=\"--h:\($1)px;--d:\(Double($0) * 0.09)s\"></i>" }
        .joined()
    return """
    <!doctype html>
    <html lang="en">
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Pendant</title>
    <style>
    html { background: #000; color-scheme: dark; }
    body { margin: 0; height: 100vh; display: grid; place-items: center; color: #fff; cursor: default; -webkit-user-select: none;
      font: 17px/1.5 -apple-system, BlinkMacSystemFont, 'SF Pro Text', system-ui, sans-serif; -webkit-font-smoothing: antialiased;
      background: #000 radial-gradient(900px 520px at 50% -160px, rgba(212,255,82,.13), transparent 70%) no-repeat; }
    main { width: min(100% - 56px, 21em); text-align: center; animation: appear .5s ease .6s both; }
    .stuck main { animation-delay: 0s; }
    .wave { display: flex; justify-content: center; align-items: center; gap: 5px; height: 44px; margin-bottom: 26px; }
    .wave i { width: 4px; height: var(--h); border-radius: 2px; background: #D4FF52; box-shadow: 0 0 10px rgba(212,255,82,.45);
      animation: lift 1.6s ease-in-out var(--d) infinite; }
    .stuck .wave i { height: 4px; background: rgba(255,255,255,.3); box-shadow: none; animation: none; }
    h1 { margin: 0 0 6px; font-size: 20px; line-height: 1.3; font-weight: 600; letter-spacing: -.01em; }
    p { margin: 0; font-size: 15px; color: rgba(255,255,255,.56); text-wrap: balance; }
    .why { color: rgba(255,255,255,.86); text-wrap: pretty; }
    .note { margin-top: 14px; font-size: 13px; }
    @keyframes appear { from { opacity: 0; } }
    @keyframes lift { 0%, 100% { transform: scaleY(.16); opacity: .4; } 50% { transform: none; opacity: 1; } }
    @media (prefers-reduced-motion: reduce) { .wave i { animation: none; } }
    </style>
    <body class="\(stuck ? "stuck" : "")">
    <main role="status">
    <div class="wave" aria-hidden="true">\(bars)</div>
    \(words)
    </main>
    </body>
    </html>
    """
}
