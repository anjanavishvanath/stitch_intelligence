// Shimmering placeholders shown while a page's first fetch is in flight.

export function SkeletonBlock({ height = 16, width = "100%", className = "" }) {
    return <div className={`skeleton ${className}`} style={{ height, width }} aria-hidden="true" />;
}

// KPI strip + a row of tiles + a chart: the shape of Dashboard / OperatorDetail.
export function PageSkeleton({ tiles = 4, rows = true, chart = true }) {
    return (
        <div className="skeleton-page" role="status" aria-label="Loading">
            <div className="summary-strip">
                {Array.from({ length: tiles }, (_, i) => (
                    <div key={i} className="summary-stat summary-stat--muted">
                        <SkeletonBlock height={10} width="45%" />
                        <SkeletonBlock height={30} width="60%" className="skeleton--mt" />
                        <SkeletonBlock height={10} width="70%" className="skeleton--mt" />
                    </div>
                ))}
            </div>
            {rows && (
                <div className="lines-row section">
                    {Array.from({ length: 3 }, (_, i) => <SkeletonBlock key={i} height={110} />)}
                </div>
            )}
            {chart && <SkeletonBlock height={240} />}
        </div>
    );
}

// Placeholder cards for a .grid-view while the list loads.
export function SkeletonCards({ count = 3, height = 150 }) {
    return Array.from({ length: count }, (_, i) => <SkeletonBlock key={i} height={height} />);
}

// Placeholder rows for a table or stacked list.
export function SkeletonRows({ count = 5 }) {
    return (
        <div className="skeleton-rows" role="status" aria-label="Loading">
            {Array.from({ length: count }, (_, i) => <SkeletonBlock key={i} height={36} />)}
        </div>
    );
}
