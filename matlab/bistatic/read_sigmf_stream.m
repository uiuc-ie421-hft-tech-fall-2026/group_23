function [x, info] = read_sigmf_stream(base, zeroFill)
%READ_SIGMF_STREAM Read one I1 recording (docs/interfaces.md) into a complex column.
%   [x, info] = read_sigmf_stream('captures/run7/rx1_ch005') reads
%   rx1_ch005.sigmf-meta/.sigmf-data in a run directory. Samples lost in transit are not in
%   the file; with zeroFill (default true) they come back as zeros, so x(n)
%   is stream sample index info.start_index + n - 1 on every receiver.
%
%   info fields: meta (decoded JSON), fs, frequency, start_index,
%   gaps (rows of [first_missing_index, count]), valid (logical, false where
%   zero-filled).
%
%   Untested in MATLAB so far: mirrors pluto_channelizer/sigmf_io.py read().
if nargin < 2, zeroFill = true; end
base = regexprep(char(base), '\.sigmf-(meta|data)$', '');

meta = jsondecode(fileread([base '.sigmf-meta']));
g = meta.global;
types = struct('ci16_le', 'int16', 'ci8', 'int8', 'cf32_le', 'single');
dt = g.core_datatype;
if ~isfield(types, dt), error('unsupported datatype %s', dt); end

fid = fopen([base '.sigmf-data'], 'r', 'ieee-le');
c = onCleanup(@() fclose(fid));
raw = fread(fid, [2, Inf], ['*' types.(dt)]);
data = complex(double(raw(1, :)), double(raw(2, :))).';

caps = meta.captures;
if ~iscell(caps), caps = num2cell(caps); end   % jsondecode gives a cell if fields differ
n = numel(caps);
start = zeros(n, 1); gidx = zeros(n, 1);
for i = 1:n
    start(i) = caps{i}.core_sample_start;
    if isfield(caps{i}, 'core_global_index'), gidx(i) = caps{i}.core_global_index;
    else, gidx(i) = start(i); end
end
[start, order] = sort(start); gidx = gidx(order);
edges = [start; numel(data)];

pieces = {}; valid = {}; gaps = zeros(0, 2);
for i = 1:n
    if i > 1
        missing = gidx(i) - (gidx(i-1) + start(i) - start(i-1));
        if missing < 0, error('capture %d overlaps the previous one', i); end
        if missing > 0
            gaps(end+1, :) = [gidx(i) - missing, missing]; %#ok<AGROW>
            if zeroFill
                pieces{end+1} = zeros(missing, 1); valid{end+1} = false(missing, 1); %#ok<AGROW>
            end
        end
    end
    seg = data(edges(i)+1:edges(i+1));
    pieces{end+1} = seg; valid{end+1} = true(numel(seg), 1); %#ok<AGROW>
end
x = vertcat(pieces{:});

info.meta = meta;
info.fs = g.core_sample_rate;
info.frequency = [];
if isfield(caps{1}, 'core_frequency'), info.frequency = caps{1}.core_frequency; end
info.start_index = gidx(1);
info.gaps = gaps;
info.valid = vertcat(valid{:});
end
