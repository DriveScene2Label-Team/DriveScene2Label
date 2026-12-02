package com.example.demo.nuscenes.repository;
import com.example.demo.nuscenes.domain.Scene;
import java.util.List;
import java.util.Optional;
import org.springframework.data.repository.Repository;
import org.springframework.data.jpa.repository.Query;
public interface SceneRepository extends Repository<Scene, Long> {
 @Query(value="SELECT s.* FROM scene s JOIN dataset d ON d.id=s.dataset_id WHERE s.id=:id AND d.deletion_requested_at IS NULL",nativeQuery=true)
 Optional<Scene> findById(Long id);
 @Query(value="SELECT * FROM scene WHERE dataset_id = :datasetId ORDER BY name", nativeQuery=true)
 List<Scene> findByDatasetId(long datasetId);
}
