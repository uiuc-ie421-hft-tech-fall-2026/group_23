function compare_with_python(refBase, survBase, outFile, maxDelay, maxDoppler, taps, batch)
%COMPARE_WITH_PYTHON Run read_sigmf_stream + eca + caf_batches and write P.
%   Writes P (float64, column-major, maxDelay+1 rows) to outFile plus a
%   text line "rows cols peakDelay peakDoppler" on stdout, for
%   tests/test_matlab.py to compare against the Python reference.
[ref, ri] = read_sigmf_stream(refBase);
[surv, ~] = read_sigmf_stream(survBase);
clean = eca(ref, surv, taps, batch);
[P, delays, doppler] = caf_batches(ref, clean, ri.fs, maxDelay, maxDoppler);
fid = fopen(outFile, 'w'); fwrite(fid, P, 'double'); fclose(fid);
[~, i] = max(P(:)); [r, c] = ind2sub(size(P), i);
fprintf('RESULT %d %d %.9g %.9g\n', size(P, 1), size(P, 2), delays(r), doppler(c));
end
