function [P, delays, doppler] = caf_batches(ref, surv, fs, maxDelay, maxDoppler)
%CAF_BATCHES Cross-ambiguity |CAF|^2 by the batches algorithm.
%   [P, delays, doppler] = caf_batches(ref, surv, fs, maxDelay, maxDoppler)
%   P is (maxDelay+1)-by-nDoppler, delays in s, doppler in Hz (centred).
%   Block length D = floor(fs/(2*maxDoppler)); Hann window across blocks.
%   Matches pluto_channelizer.bistatic.caf.
ref = double(ref(:)); surv = double(surv(:));
if nargin < 5, maxDoppler = 500; end
d = max(1, floor(fs / (2 * maxDoppler)));
nb = floor(numel(surv) / d);
if nb < 2, error('input shorter than two Doppler blocks'); end
n = nb * d;
win = hann(nb);
P = zeros(maxDelay + 1, nb);
for k = 0:maxDelay
    r = [zeros(k, 1); ref(1:end-k)];
    prod = surv(1:n) .* conj(r(1:n));
    blocks = sum(reshape(prod, d, nb), 1).' .* win;
    P(k+1, :) = abs(fftshift(fft(blocks))).^2;
end
delays = (0:maxDelay).' / fs;
% same bins as numpy fftshift(fftfreq(nb, d/fs))
doppler = ((0:nb-1) - floor(nb/2)) * fs / (d * nb);
end
