// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The chart drawing, in a file of its own so that the chart library downloads
 * with the first chart instead of with the shell. Import it only through
 * ChartRenderer's lazy `ChartCanvas`.
 */

import React from 'react';
import { Chart as ChartJS, CategoryScale, LinearScale, RadialLinearScale, PointElement, LineElement, BarElement, ArcElement, Filler, Tooltip, Legend, Title } from 'chart.js';
import { Bar, Line, Pie, Doughnut, Radar, PolarArea, Scatter, Bubble } from 'react-chartjs-2';

ChartJS.register(CategoryScale, LinearScale, RadialLinearScale, PointElement, LineElement, BarElement, ArcElement, Filler, Tooltip, Legend, Title);

const CHART_COMPONENTS: Record<string, React.ComponentType<any>> = {
	bar: Bar,
	line: Line,
	pie: Pie,
	doughnut: Doughnut,
	radar: Radar,
	polarArea: PolarArea,
	scatter: Scatter,
	bubble: Bubble,
};

export interface ChartCanvasProps {
	/** The config as written: what shows if this file could not be loaded. */
	config: string;
	/** The parsed config, its function strings stripped. */
	chart: Record<string, any>;
}

const ChartCanvas: React.FC<ChartCanvasProps> = ({ chart: { type, data, options = {} } }) => {
	const ChartComponent = Object.prototype.hasOwnProperty.call(CHART_COMPONENTS, type) ? CHART_COMPONENTS[type] : Bar;
	return <ChartComponent data={data} options={{ ...options, responsive: true, maintainAspectRatio: true }} />;
};

export default ChartCanvas;
