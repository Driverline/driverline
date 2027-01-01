import type { LoadedDataset } from '../types';

type DatasetInfo = Pick<LoadedDataset, 'timeframe' | 'version' | 'source_type' | 'source_label'>;

export function isSampleSource(sourceType: string): boolean {
  return sourceType === 'sample';
}

export function sourceTypeName(sourceType: string): string {
  return sourceType
    .split('_')
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ');
}

export function datasetSourceText(dataset: LoadedDataset): string {
  return `${dataset.display_name} (${dataset.timeframe}, version ${dataset.version}) — ${dataset.source_label} [${sourceTypeName(dataset.source_type)}]`;
}

function sampleInstrumentList(datasets: LoadedDataset[]): string {
  return datasets
    .filter((dataset) => isSampleSource(dataset.source_type))
    .map((dataset) => `${dataset.display_name} (${dataset.timeframe})`)
    .join(', ');
}

export function loadedDataSummary(datasets: LoadedDataset[]): string {
  const realDatasets = datasets.filter((dataset) => !isSampleSource(dataset.source_type));
  const sampleNames = sampleInstrumentList(datasets);

  if (realDatasets.length > 0) {
    const realText = `Loaded price data: ${realDatasets.map(datasetSourceText).join('; ')}.`;
    return sampleNames ? `${realText} Generated sample data is also loaded for: ${sampleNames}.` : realText;
  }
  if (sampleNames) {
    return 'Loaded price data is generated sample data, not historical market data.';
  }
  return 'No validated price dataset is loaded yet.';
}

export function sessionDataSummary(current: DatasetInfo, datasets: LoadedDataset[]): string {
  const realDatasets = datasets.filter((dataset) => !isSampleSource(dataset.source_type));
  const sampleNames = sampleInstrumentList(datasets);

  if (isSampleSource(current.source_type)) {
    const sampleText = 'Current session price data is generated sample data, not historical market data.';
    return realDatasets.length > 0
      ? `${sampleText} Real data is also loaded: ${realDatasets.map(datasetSourceText).join('; ')}.`
      : sampleText;
  }

  const currentText = `Current session price data: ${current.source_label} (${current.timeframe}, version ${current.version}, ${sourceTypeName(current.source_type)}).`;
  return sampleNames ? `${currentText} Generated sample data is also loaded for: ${sampleNames}.` : currentText;
}
