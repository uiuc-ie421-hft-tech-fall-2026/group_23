function clean = eca(ref, surv, taps, batch)
%ECA Extensive cancellation: remove delayed copies of ref from surv.
%   clean = eca(ref, surv, taps, batch) least-squares fits surv onto ref
%   delayed by 0..taps-1 samples, per batch of samples (default: one batch),
%   and returns the residual. Matches pluto_channelizer.bistatic.eca.
ref = double(ref(:)); surv = double(surv(:));
n = numel(surv);
if nargin < 3, taps = 32; end
if nargin < 4 || isempty(batch), batch = n; end
X = zeros(n, taps);
for k = 0:taps-1
    X(k+1:end, k+1) = ref(1:end-k);
end
clean = zeros(n, 1);
for s = 1:batch:n
    e = min(s + batch - 1, n);
    w = X(s:e, :) \ surv(s:e);
    clean(s:e) = surv(s:e) - X(s:e, :) * w;
end
end
