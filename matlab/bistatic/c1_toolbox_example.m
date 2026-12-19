%C1_TOOLBOX_EXAMPLE Run Radar Toolbox's bistatic TX/RX/target example headless.
%   Fetches it with openExample, runs it, saves c1_example.png in the current
%   folder and prints the direct and target paths it computed. On Wayland,
%   start MATLAB with QT_QPA_PLATFORM=xcb or openExample crashes.
here = pwd;
set(groot, 'defaultFigureVisible', 'off');
openExample('radar/BistaticTransmitterAndReceiverWithTargetExample');
BistaticTransmitterAndReceiverWithTargetExample;
exportgraphics(gcf, fullfile(here, 'c1_example.png'));
cd(here);
c = physconst('LightSpeed');
for i = 1:numel(proppaths)
    p = proppaths(i);
    fprintf('path %d: length %.1f m, delay %.3f us, Doppler %.2f Hz, loss %.1f dB\n', ...
        i, p.PathLength, p.PathLength / c * 1e6, p.DopplerShift, p.PathLoss);
end
